// Page sessions that outlive one call: an isolate, its context and the command function that
// live/web.js returns in session mode. scripts/build-live includes this at the end of v8.cc.
#include <atomic>
#include <unordered_map>
#include <vector>

namespace {

#include "modules.inc"

constexpr size_t kMaxSessions = 64;
constexpr size_t kSessionHeapBytes = 128u << 20;
// Statuses next to those in v8.cc.
constexpr int32_t kClosed = 5;
constexpr int32_t kTooMany = 6;

#ifndef ICHOR_WEB_CODE
// Compiled code of live/web.js, shared by all sessions because every page needs the same library.
// It holds bytecode and constants, never objects or anything from a page. Page scripts are not
// cached. V8 compiles the source as usual if it rejects the cache.
class LibraryCode {
 public:
  v8::MaybeLocal<v8::Script> Compile(v8::Local<v8::Context> context, v8::Local<v8::String> code) {
    using Cached = v8::ScriptCompiler::CachedData;
    const Cached* ready = ready_.load(std::memory_order_acquire);
    // The source owns this view, which does not own the bytes.
    v8::ScriptCompiler::Source source(code, ready ? new Cached(ready->data, ready->length) : nullptr);
    return v8::ScriptCompiler::Compile(context, &source,
        ready ? v8::ScriptCompiler::kConsumeCodeCache : v8::ScriptCompiler::kNoCompileOptions);
  }
  bool missing() const {
    return ready_.load(std::memory_order_acquire) == nullptr;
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
#endif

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
  std::string pending_url;
  bool prebound = false;

  Session() {
    v8::Isolate::CreateParams params;
    params.array_buffer_allocator = buffers.get();
    params.constraints.ConfigureDefaultsFromHeapSize(0, kSessionHeapBytes);
#ifdef ICHOR_WEB_CODE
    params.snapshot_blob = &session_blob;
#endif
    v8::Isolate* iso = v8::Isolate::New(params);
    if (iso == nullptr) return;
    host.iso = iso;
    watchdog.emplace(iso);
    v8::Locker lock(iso);
    v8::Isolate::Scope isolate_scope(iso);
    v8::HandleScope handles(iso);
    iso->SetData(0, &host);
    iso->SetData(1, &modules.emplace());
    iso->SetMicrotasksPolicy(v8::MicrotasksPolicy::kExplicit);
    iso->SetPromiseRejectCallback(PromiseRejected);
    v8::Local<v8::Context> ctx = v8::Context::New(iso);
    context.Reset(iso, ctx);
#ifdef ICHOR_WEB_CODE
    v8::Context::Scope context_scope(ctx);
    v8::Local<v8::Value> main, cmd;
    v8::Local<v8::Function> install_modules;
    if (v8::Function::New(ctx, Modules::Install).ToLocal(&install_modules) &&
        ctx->GetDataFromSnapshotOnce<v8::Value>(0).ToLocal(&main) &&
        StartPage(iso, ctx, main, v8::String::Empty(iso), v8::Null(iso), install_modules).ToLocal(&cmd) &&
        cmd->IsFunction()) {
      command.Reset(iso, cmd.As<v8::Function>());
      prebound = true;
    }
#endif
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
#ifndef ICHOR_WEB_CODE
    if (!library_code.missing()) return;
    v8::Locker lock(host.iso);
    v8::Isolate::Scope isolate_scope(host.iso);
    v8::HandleScope handles(host.iso);
    if (!library.IsEmpty()) library_code.Save(library.Get(host.iso));
#endif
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

#ifdef ICHOR_WEB_CODE
// Background pool of unused isolates with no page, URL, or armed watchdog, plus an async disposer
// so closing an old page never blocks navigation. After checkout a session can only be disposed.
class NextSession {
 public:
  static constexpr size_t kReadyCount = 4;

  void Prepare() {
    std::unique_lock lock(mutex);
    for (;;) {
      wake.wait(lock, [&] { return quit || ready.size() + preparing < kReadyCount; });
      if (quit) return;
      preparing++;
      lock.unlock();
      auto fresh = std::make_shared<Session>();
      if (fresh->watchdog) fresh->watchdog->Start();
      lock.lock();
      preparing--;
      if (!quit && ready.size() < kReadyCount) {
        ready.push_back(std::move(fresh));
      } else {
        lock.unlock();
        fresh.reset();
        lock.lock();
      }
    }
  }

  void Reap() {
    std::unique_lock lock(mutex);
    for (;;) {
      reap_wake.wait(lock, [&] { return quit || !retired.empty(); });
      if (retired.empty()) {
        if (quit) return;
        continue;
      }
      auto old = std::move(retired.back());
      retired.pop_back();
      lock.unlock();
      old.reset();
      lock.lock();
    }
  }

  void Dispose(std::shared_ptr<Session> closed) {
    {
      std::lock_guard lock(mutex);
      retired.push_back(std::move(closed));
    }
    reap_wake.notify_one();
  }

  NextSession()
      : first([this] { Prepare(); }),
        second([this] { Prepare(); }),
        reaper([this] { Reap(); }) {}

  ~NextSession() {
    {
      std::lock_guard lock(mutex);
      quit = true;
    }
    wake.notify_all();
    reap_wake.notify_all();
    first.join();
    second.join();
    reaper.join();
  }

  std::shared_ptr<Session> Take() {
    std::shared_ptr<Session> session;
    {
      std::lock_guard lock(mutex);
      if (!ready.empty()) {
        session = std::move(ready.back());
        ready.pop_back();
      }
    }
    if (!session) return std::make_shared<Session>();
    wake.notify_all();
    return session;
  }

 private:
  std::mutex mutex;
  std::condition_variable wake;
  std::condition_variable reap_wake;
  std::vector<std::shared_ptr<Session>> ready;
  std::vector<std::shared_ptr<Session>> retired;
  size_t preparing = 0;
  bool quit = false;
  std::thread first, second, reaper;
};

NextSession& Pending() {
  static NextSession next;
  return next;
}
#endif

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
#ifdef ICHOR_WEB_CODE
  if (std::string_view(reinterpret_cast<const char*>(web), web_len) != session_code_sha) return kFailed;
  auto session = Pending().Take();
#else
  auto session = std::make_shared<Session>();
#endif
  session->host.page = page;
  if (session->host.iso == nullptr) return kFailed;
  if (!AllSessions().Add(page, session)) return kTooMany;
#ifdef ICHOR_WEB_CODE
  if (session->prebound) {
    session->pending_url.assign(reinterpret_cast<const char*>(url), url_len);
    return kDone;
  }
#endif
  Status status = session->Enter(timeout_ms, [&](v8::Isolate* iso, v8::Local<v8::Context> context)
                                                 -> v8::MaybeLocal<v8::Value> {
    v8::Local<v8::String> page_url;
    v8::Local<v8::Value> main, command;
    v8::Local<v8::Function> install_modules;
    if (!Text{url, url_len}.In(iso).ToLocal(&page_url) ||
        !v8::Function::New(context, Modules::Install).ToLocal(&install_modules)) return {};
#ifdef ICHOR_WEB_CODE
    if (!context->GetDataFromSnapshotOnce<v8::Value>(0).ToLocal(&main)) return {};
#else
    v8::Local<v8::String> code;
    v8::Local<v8::Script> script;
    if (!Text{web, web_len}.In(iso).ToLocal(&code) ||
        !library_code.Compile(context, code).ToLocal(&script) || !script->Run(context).ToLocal(&main)) {
      return {};
    }
    if (library_code.missing()) session->library.Reset(iso, script->GetUnboundScript());
#endif
    if (!StartPage(iso, context, main, page_url, v8::Null(iso), install_modules).ToLocal(&command)) return {};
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
    if (session->prebound) {
      session->prebound = false;
      v8::Local<v8::String> page_url;
      if (!Str(iso, session->pending_url.data(), session->pending_url.size()).ToLocal(&page_url)) return {};
      session->pending_url.clear();
      v8::Local<v8::Value> args[] = {text, page_url};
      return session->command.Get(iso)->Call(context, v8::Undefined(iso), 2, args);
    }
    v8::Local<v8::Value> args[] = {text};
    return session->command.Get(iso)->Call(context, v8::Undefined(iso), 1, args);
  });
  if (status == kOutOfMemory) AllSessions().Remove(page);  // Its heap is not worth keeping.
  return status;
}

// Frees a session once no call uses it. An unknown handle is fine.
extern "C" void ichor_v8_session_close(uint64_t page, uint64_t save_code) {
  auto session = AllSessions().Remove(page);
#ifdef ICHOR_WEB_CODE
  if (session) Pending().Dispose(std::move(session));
#else
  if (session && save_code) session->SaveLibrary();
#endif
}
