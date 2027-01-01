// Page sessions that outlive one call: an isolate, its context and the command function that
// live/web.js returns in session mode. scripts/build-live includes this at the end of v8.cc.
#include <atomic>
#include <unordered_map>

namespace {

#include "modules.inc"

constexpr size_t kMaxSessions = 64;
constexpr size_t kSessionHeapBytes = 128u << 20;
// Statuses next to those in v8.cc.
constexpr int32_t kClosed = 5;
constexpr int32_t kTooMany = 6;

// Compiled code of live/web.js, shared by all sessions because every page needs the same library.
// It holds bytecode and constants, never objects or anything from a page. Page scripts are not
// cached. V8 compiles the source as usual if it rejects the cache.
class LibraryCode {
 public:
  v8::MaybeLocal<v8::Script> Compile(v8::Local<v8::Context> context, v8::Local<v8::String> code) {
#ifdef ICHOR_WEB_CODE
    return CompileWeb(context, code, true);
#else
    using Cached = v8::ScriptCompiler::CachedData;
    const Cached* ready = ready_.load(std::memory_order_acquire);
    // The source owns this view, which does not own the bytes.
    v8::ScriptCompiler::Source source(code, ready ? new Cached(ready->data, ready->length) : nullptr);
    return v8::ScriptCompiler::Compile(context, &source,
        ready ? v8::ScriptCompiler::kConsumeCodeCache : v8::ScriptCompiler::kNoCompileOptions);
#endif
  }
  bool missing() const {
#ifdef ICHOR_WEB_CODE
    return false;
#else
    return ready_.load(std::memory_order_acquire) == nullptr;
#endif
  }
  // Call after a page has used `script`, so the functions it needed are compiled.
  void Save(v8::Local<v8::UnboundScript> script) {
    const v8::ScriptCompiler::CachedData* none = nullptr;
    auto* made = v8::ScriptCompiler::CreateCodeCache(script);
    if (made && !ready_.compare_exchange_strong(none, made, std::memory_order_acq_rel)) delete made;
  }

 private:
  std::atomic<const v8::ScriptCompiler::CachedData*> ready_{nullptr};  // Set once and never freed.
};
LibraryCode library_code;

// CDP workers are threads, so consecutive calls to one session come from different threads.
// Every use of its isolate holds a v8::Locker.
struct Session {
  std::unique_ptr<v8::ArrayBuffer::Allocator> buffers{v8::ArrayBuffer::Allocator::NewDefaultAllocator()};
  Host host{};
  std::optional<Modules> modules;
  v8::Global<v8::Context> context;
  v8::Global<v8::Function> command;
  v8::Global<v8::UnboundScript> library;  // Only while library_code is missing.
  // One thread for each open session, from its first call until it is destroyed.
  std::optional<Watchdog> watchdog;

  explicit Session(uint64_t page) {
    v8::Isolate::CreateParams params;
    params.array_buffer_allocator = buffers.get();
    params.constraints.ConfigureDefaultsFromHeapSize(0, kSessionHeapBytes);
    v8::Isolate* iso = v8::Isolate::New(params);
    if (iso == nullptr) return;
    host.iso = iso;
    host.page = page;
    watchdog.emplace(iso);
    v8::Locker lock(iso);
    v8::Isolate::Scope isolate_scope(iso);
    v8::HandleScope handles(iso);
    iso->SetData(0, &host);
    iso->SetData(1, &modules.emplace());
    iso->SetMicrotasksPolicy(v8::MicrotasksPolicy::kExplicit);
    iso->SetPromiseRejectCallback(PromiseRejected);
    context.Reset(iso, v8::Context::New(iso));
  }

  ~Session() {
    if (host.iso == nullptr) return;
    watchdog.reset();  // Joins its thread, which must not outlive the isolate.
    {
      v8::Locker lock(host.iso);
      v8::Isolate::Scope isolate_scope(host.iso);
      command.Reset();
      library.Reset();
      context.Reset();
      host.on_reject.Reset();
      modules.reset();
    }
    host.iso->Dispose();
  }

  void SaveLibrary() {
    if (!library_code.missing()) return;
    v8::Locker lock(host.iso);
    v8::Isolate::Scope isolate_scope(host.iso);
    v8::HandleScope handles(host.iso);
    if (!library.IsEmpty()) library_code.Save(library.Get(host.iso));
  }

  Session(const Session&) = delete;
  Session& operator=(const Session&) = delete;

  // Runs `work` within the limits. Its result, or what it threw, goes to Blood as text.
  template <class Work>
  Status Enter(uint64_t timeout_ms, Work work) {
    v8::Isolate* iso = host.iso;
    v8::Locker lock(iso);
    v8::Isolate::Scope isolate_scope(iso);
    v8::HandleScope handles(iso);
    v8::Local<v8::Context> here = context.Get(iso);
    v8::Context::Scope context_scope(here);
    v8::TryCatch caught(iso);
    watchdog->Arm(timeout_ms);  // The Locker admits one call at a time.
    iso->AddNearHeapLimitCallback(Watchdog::NearHeapLimit, &*watchdog);
    v8::Local<v8::Value> value;
    bool ok = work(iso, here).ToLocal(&value);
    if (!ok) value = caught.Exception();
    if (!value.IsEmpty() && !caught.HasTerminated() && !iso->IsExecutionTerminating()) {
      v8::TryCatch conversion(iso);
      v8::String::Utf8Value text(iso, value);
      if (*text) ichor_live_result(host.page, Bytes(*text), text.length());
    }
    iso->RemoveNearHeapLimitCallback(Watchdog::NearHeapLimit, 0);
    Status limit = watchdog->Disarm();
    if (limit == kDone) return ok ? kDone : kThrew;
    iso->CancelTerminateExecution();  // So a late stop does not hit the next command.
    return limit;
  }
};

struct Sessions {
  std::mutex mutex;
  std::unordered_map<uint64_t, std::shared_ptr<Session>> open;

  std::shared_ptr<Session> Find(uint64_t page) {
    std::lock_guard lock(mutex);
    auto at = open.find(page);
    return at == open.end() ? nullptr : at->second;
  }
  bool Add(uint64_t page, std::shared_ptr<Session> session) {
    std::lock_guard lock(mutex);
    return open.size() < kMaxSessions && open.emplace(page, std::move(session)).second;
  }
  // The caller drops the last reference, so an isolate is never disposed under the mutex.
  std::shared_ptr<Session> Remove(uint64_t page) {
    std::lock_guard lock(mutex);
    auto at = open.find(page);
    if (at == open.end()) return nullptr;
    auto session = std::move(at->second);
    open.erase(at);
    return session;
  }
};

// Never freed, so a worker that is still running at exit does not lose it.
Sessions& AllSessions() {
  static auto* sessions = new Sessions;
  return *sessions;
}

}  // namespace

// Starts a session for the Blood page `page`, which is also the session's handle.
extern "C" int32_t ichor_v8_session_open(const uint8_t* web, size_t web_len, const uint8_t* url,
                                         size_t url_len, uint64_t page, uint64_t timeout_ms) {
  StartV8();
  auto session = std::make_shared<Session>(page);
  if (session->host.iso == nullptr) return kFailed;
  if (!AllSessions().Add(page, session)) return kTooMany;
  Status status = session->Enter(timeout_ms, [&](v8::Isolate* iso, v8::Local<v8::Context> context)
                                                 -> v8::MaybeLocal<v8::Value> {
    v8::Local<v8::String> code, page_url;
    v8::Local<v8::Script> script;
    v8::Local<v8::Value> main, command;
    v8::Local<v8::Function> dom, run, microtasks, on_reject, install_modules;
    if (!Text{web, web_len}.In(iso).ToLocal(&code) || !Text{url, url_len}.In(iso).ToLocal(&page_url) ||
        !v8::Function::New(context, Dom).ToLocal(&dom) ||
        !v8::Function::New(context, RunScript).ToLocal(&run) ||
        !v8::Function::New(context, Microtasks).ToLocal(&microtasks) ||
        !v8::Function::New(context, OnReject).ToLocal(&on_reject) ||
        !v8::Function::New(context, Modules::Install).ToLocal(&install_modules) ||
        !library_code.Compile(context, code).ToLocal(&script) || !script->Run(context).ToLocal(&main)) {
      return {};
    }
    if (library_code.missing()) session->library.Reset(iso, script->GetUnboundScript());
    v8::Local<v8::Value> args[] = {dom, run, microtasks, on_reject, page_url, v8::Null(iso), install_modules};
    if (!main.As<v8::Function>()->Call(context, v8::Undefined(iso), 7, args).ToLocal(&command)) return {};
    if (!command->IsFunction()) {
      iso->ThrowException(v8::String::NewFromUtf8Literal(iso, "live/web.js has no session mode"));
      return {};
    }
    session->command.Reset(iso, command.As<v8::Function>());
    return v8::String::Empty(iso);
  });
  if (status != kDone) AllSessions().Remove(page);
  return status;
}

// Sends one JSON command. The reply goes to ichor_live_result.
extern "C" int32_t ichor_v8_session_call(uint64_t page, const uint8_t* command, size_t command_len,
                                         uint64_t timeout_ms) {
  auto session = AllSessions().Find(page);
  if (session == nullptr) return kClosed;
  Status status = session->Enter(timeout_ms, [&](v8::Isolate* iso, v8::Local<v8::Context> context)
                                                 -> v8::MaybeLocal<v8::Value> {
    v8::Local<v8::String> text;
    if (!Text{command, command_len}.In(iso).ToLocal(&text)) return {};
    v8::Local<v8::Value> args[] = {text};
    return session->command.Get(iso)->Call(context, v8::Undefined(iso), 1, args);
  });
  if (status == kOutOfMemory) AllSessions().Remove(page);  // Its heap is not worth keeping.
  return status;
}

// Frees a session once no call uses it. An unknown handle is fine.
extern "C" void ichor_v8_session_close(uint64_t page, uint64_t save_code) {
  auto session = AllSessions().Remove(page);
  if (session && save_code) session->SaveLibrary();
}
