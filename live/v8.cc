// Thin C ABI over V8. Blood owns the page and live/web.js defines the Web APIs.
// Builds with V8 12.4 and later.
#include <algorithm>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <iterator>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <string_view>
#include <thread>
#include <unordered_map>
#include <vector>

#include "libplatform/libplatform.h"
#include "v8.h"

extern "C" {
int32_t ichor_live_dom(uint64_t page, const uint8_t* op, size_t op_len, uint32_t a, uint32_t b,
                       uint32_t c, const uint8_t* s, size_t s_len, const uint8_t* t, size_t t_len,
                       int64_t* value);
void ichor_live_reply(uint64_t page, uint8_t* out, size_t cap);
void ichor_live_result(uint64_t page, const uint8_t* text, size_t len);
}

#ifndef ICHOR_V8_BUILD
#define ICHOR_V8_BUILD "shared"
#endif
#define ICHOR_TEXT_(x) #x
#define ICHOR_TEXT(x) ICHOR_TEXT_(x)
// Lets tests/live.py tell which V8 a binary was built with.
extern "C" __attribute__((used)) const char ichor_v8_build[] =
    "ichor-v8-build: " ICHOR_V8_BUILD " " ICHOR_TEXT(V8_MAJOR_VERSION) "." ICHOR_TEXT(V8_MINOR_VERSION);

namespace {

using Args = v8::FunctionCallbackInfo<v8::Value>;

enum Status : int32_t { kDone = 0, kThrew = 1, kTimedOut = 2, kOutOfMemory = 3, kFailed = 4 };

constexpr size_t kHeapBytes = 512u << 20;

struct Host {
  v8::Isolate* iso;
  uint64_t page;
  v8::Global<v8::Function> on_reject;
};

Host* HostOf(v8::Isolate* iso) { return static_cast<Host*>(iso->GetData(0)); }

const uint8_t* Bytes(const char* s) { return reinterpret_cast<const uint8_t*>(s); }

v8::MaybeLocal<v8::String> Str(v8::Isolate* iso, const char* s, size_t len) {
  if (len > static_cast<size_t>(v8::String::kMaxLength)) {
    iso->ThrowException(v8::Exception::RangeError(v8::String::NewFromUtf8Literal(iso, "text is too long")));
    return {};
  }
  return v8::String::NewFromUtf8(iso, s, v8::NewStringType::kNormal, static_cast<int>(len));
}

// A JavaScript value as UTF-8. Scripts make over 100,000 DOM calls on a large page, and
// most pass short or empty strings, so those are written to the stack.
class Utf8 {
 public:
  Utf8(v8::Isolate* iso, v8::Local<v8::Value> value) {
#if V8_MAJOR_VERSION >= 14
    if (value->IsString()) {
      auto text = value.As<v8::String>();
      size_t units = static_cast<size_t>(text->Length());
      if (units * 3 <= sizeof small_) {  // UTF-8 needs at most 3 bytes per UTF-16 unit.
        data_ = small_;
        if (units != 0) {
          len_ = text->WriteUtf8V2(iso, small_, sizeof small_, v8::String::WriteFlags::kReplaceInvalidUtf8);
        }
        return;
      }
    }
#endif
    large_.emplace(iso, value);
    data_ = **large_;
    len_ = static_cast<size_t>(large_->length());
  }
  bool ok() const { return data_ != nullptr; }  // False if conversion threw or was terminated.
  const uint8_t* data() const { return Bytes(data_); }
  size_t len() const { return len_; }

 private:
  char small_[192];
  const char* data_ = nullptr;
  size_t len_ = 0;
  std::optional<v8::String::Utf8Value> large_;
};

void StartV8() {
  // V8 allows one initialization per process, so the platform lives until exit.
  static v8::Platform* platform = [] {
    // TurboFan in V8 14.6 and 15.8 drops the interrupt check from loops that call some C++ built-ins,
    // such as `while (true) new Array(1000).fill(1)`. Such a loop would ignore its deadline.
    v8::V8::SetFlagsFromString("--no-turbofan");
    v8::Platform* p = v8::platform::NewDefaultPlatform(1).release();
    v8::V8::InitializePlatform(p);
    v8::V8::Initialize();
    return p;
  }();
  (void)platform;
}

// dom(op, a, b, c, s, t): one operation on the Blood page.
void Dom(const Args& info) {
  v8::Isolate* iso = info.GetIsolate();
  auto context = iso->GetCurrentContext();
  uint32_t id[3];
  for (int i = 0; i < 3; i++) {
    if (!info[i + 1]->Uint32Value(context).To(&id[i])) return;
  }
  Utf8 op(iso, info[0]), s(iso, info[4]), t(iso, info[5]);
  if (!op.ok() || !s.ok() || !t.ok()) return;
  uint64_t page = HostOf(iso)->page;
  int64_t value = 0;
  int32_t kind = ichor_live_dom(page, op.data(), op.len(), id[0], id[1], id[2], s.data(), s.len(),
                                t.data(), t.len(), &value);
  if (kind == 0) return info.GetReturnValue().SetNull();
  if (kind == 1) {
    // A small integer needs no allocation.
    if (value >= 0 && value <= INT32_MAX) return info.GetReturnValue().Set(static_cast<int32_t>(value));
    return info.GetReturnValue().Set(static_cast<double>(value));
  }
  size_t len = static_cast<size_t>(value);
  if (kind == 2 && len == 0) return info.GetReturnValue().SetEmptyString();
  char small[256];
  std::string large;
  if (len > sizeof small) large.resize(len);
  char* reply = len > sizeof small ? large.data() : small;
  ichor_live_reply(page, reinterpret_cast<uint8_t*>(reply), len);
  v8::Local<v8::String> text;
  if (!Str(iso, reply, len).ToLocal(&text)) return;
  if (kind == 3) {
    iso->ThrowException(v8::Exception::Error(text));
  } else {
    info.GetReturnValue().Set(text);
  }
}

// Bounded, isolate-independent V8 bytecode cache for large classic scripts (e.g. React/Vue bundles).
// Holds only immutable bytecode + constants, never page objects or closures.
class ScriptCodeCache {
 public:
  static constexpr size_t kMinBytes = 4096;
  static constexpr size_t kMaxEntries = 32;
  static constexpr size_t kMaxCacheBytes = 16u << 20;

  struct Entry {
    std::string source;
    std::vector<uint8_t> code;
  };

  std::shared_ptr<const Entry> Find(const std::string& source, uint64_t hash) {
    std::lock_guard lock(mutex_);
    auto it = entries_.find(hash);
    if (it != entries_.end() && it->second->source == source) return it->second;
    return nullptr;
  }

  void Put(std::string source, uint64_t hash, const v8::ScriptCompiler::CachedData* data) {
    if (!data || data->length <= 0) return;
    size_t bytes = static_cast<size_t>(data->length);
    std::lock_guard lock(mutex_);
    if (entries_.count(hash) || entries_.size() >= kMaxEntries || total_bytes_ + bytes > kMaxCacheBytes) return;
    auto entry = std::make_shared<Entry>();
    entry->source = std::move(source);
    entry->code.assign(data->data, data->data + data->length);
    total_bytes_ += bytes;
    entries_.emplace(hash, std::move(entry));
  }

  static uint64_t Hash(const std::string& s) {
    uint64_t h = 14695981039346656037ULL;
    for (unsigned char c : s) {
      h ^= c;
      h *= 1099511628211ULL;
    }
    return h;
  }

 private:
  std::mutex mutex_;
  std::unordered_map<uint64_t, std::shared_ptr<const Entry>> entries_;
  size_t total_bytes_ = 0;
};

ScriptCodeCache& ScriptCache() {
  static auto* cache = new ScriptCodeCache;
  return *cache;
}

// run(source, name): one classic script in the page's global scope.
void RunScript(const Args& info) {
  v8::Isolate* iso = info.GetIsolate();
  auto context = iso->GetCurrentContext();
  v8::ScriptOrigin origin(info[1]);
  v8::Local<v8::String> code = info[0].As<v8::String>();
  v8::Local<v8::Script> script;
  v8::Local<v8::Value> value;
  if (static_cast<size_t>(code->Length()) >= ScriptCodeCache::kMinBytes) {
    v8::String::Utf8Value utf8(iso, code);
    if (*utf8 && static_cast<size_t>(utf8.length()) >= ScriptCodeCache::kMinBytes) {
      std::string text(*utf8, static_cast<size_t>(utf8.length()));
      uint64_t hash = ScriptCodeCache::Hash(text);
      auto cached = ScriptCache().Find(text, hash);
      if (cached) {
        auto* view = new v8::ScriptCompiler::CachedData(
            cached->code.data(), static_cast<int>(cached->code.size()));
        v8::ScriptCompiler::Source src(code, origin, view);
        if (v8::ScriptCompiler::Compile(context, &src, v8::ScriptCompiler::kConsumeCodeCache).ToLocal(&script) &&
            script->Run(context).ToLocal(&value)) {
          info.GetReturnValue().Set(value);
        }
        return;
      }
      v8::ScriptCompiler::Source src(code, origin);
      if (v8::ScriptCompiler::Compile(context, &src, v8::ScriptCompiler::kEagerCompile).ToLocal(&script) &&
          script->Run(context).ToLocal(&value)) {
        if (auto* made = v8::ScriptCompiler::CreateCodeCache(script->GetUnboundScript())) {
          ScriptCache().Put(std::move(text), hash, made);
          delete made;
        }
        info.GetReturnValue().Set(value);
      }
      return;
    }
  }
  if (v8::Script::Compile(context, code, &origin).ToLocal(&script) &&
      script->Run(context).ToLocal(&value)) {
    info.GetReturnValue().Set(value);
  }
}

void Microtasks(const Args& info) { info.GetIsolate()->PerformMicrotaskCheckpoint(); }

void OnReject(const Args& info) {
  HostOf(info.GetIsolate())->on_reject.Reset(info.GetIsolate(), info[0].As<v8::Function>());
}

// Reports each promise that is rejected unhandled, and again if it is handled later.
void PromiseRejected(v8::PromiseRejectMessage message) {
  v8::Isolate* iso = v8::Isolate::GetCurrent();
  Host* host = HostOf(iso);
  auto event = message.GetEvent();
  bool handled = event == v8::kPromiseHandlerAddedAfterReject;
  if (host->on_reject.IsEmpty() || (!handled && event != v8::kPromiseRejectWithNoHandler)) return;
  v8::Local<v8::Value> reason = message.GetValue();
  if (reason.IsEmpty()) reason = v8::Undefined(iso);
  v8::Local<v8::Value> args[] = {message.GetPromise(), v8::Boolean::New(iso, handled), reason};
  v8::TryCatch ignored(iso);
  (void)host->on_reject.Get(iso)->Call(iso->GetCurrentContext(), v8::Undefined(iso), 3, args);
}

// Terminates JavaScript at the deadline or when the heap is nearly full. One thread serves every call
// into an isolate, one call at a time. It sleeps until the earliest deadline it knows of, so arming a
// later one does not wake it and a quick call costs two short locks. Destroy it before the isolate.
class Watchdog {
 public:
  explicit Watchdog(v8::Isolate* iso) : iso_(iso) {}
  Watchdog(const Watchdog&) = delete;
  Watchdog& operator=(const Watchdog&) = delete;

  // After this returns, nothing touches the isolate any more.
  ~Watchdog() {
    {
      std::lock_guard lock(mutex_);
      quit_ = true;
    }
    wake_.notify_one();
    if (thread_.joinable()) thread_.join();
  }

  // Starts the background thread ahead of the first Arm() so opening a session never spawns a thread.
  void Start() {
    if (!thread_.joinable()) thread_ = std::thread([this] { Watch(); });
  }

  // Starts the limits of one call. The caller has entered the isolate and calls Disarm before it leaves.
  void Arm(uint64_t ms) {
    out_of_memory_ = false;
    bool sooner;
    {
      std::lock_guard lock(mutex_);
      due_ = Clock::now() + std::chrono::milliseconds(std::min(ms, kMaxMs));
      armed_ = true;
      late_ = false;
      sooner = due_ < asleep_until_;
    }
    if (!thread_.joinable()) thread_ = std::thread([this] { Watch(); });
    else if (sooner) wake_.notify_one();
  }

  // Ends them. Once this returns, the thread cannot terminate a later call because of this one. Unless
  // the status is kDone, a termination may be pending, which the caller has to cancel to go on.
  Status Disarm() {
    std::lock_guard lock(mutex_);
    armed_ = false;
    return out_of_memory_ ? kOutOfMemory : late_ ? kTimedOut : kDone;
  }

  static size_t NearHeapLimit(void* self, size_t current, size_t) {
    auto* dog = static_cast<Watchdog*>(self);
    dog->out_of_memory_ = true;
    dog->iso_->TerminateExecution();
    return current + (128u << 20);  // Lent so the script can unwind.
  }

 private:
  using Clock = std::chrono::steady_clock;
  static constexpr uint64_t kMaxMs = uint64_t{1} << 38;  // Years, and far from overflowing the clock.

  void Watch() {
    std::unique_lock lock(mutex_);
    while (!quit_) {
      if (!armed_) {
        asleep_until_ = Clock::time_point::max();
        wake_.wait(lock);
      } else if (Clock::now() < due_) {
        asleep_until_ = due_;
        wake_.wait_until(lock, asleep_until_);
      } else if (!late_) {
        // Under the lock, so the call that is late cannot have been disarmed.
        late_ = true;
        iso_->TerminateExecution();
        due_ = Clock::now() + std::chrono::seconds(5);
      } else {
        // V8 cannot interrupt native work, so a page stuck in it ends the process.
        std::fputs("ichor: page scripts did not stop at their time limit\n", stderr);
        std::_Exit(1);
      }
    }
  }

  v8::Isolate* const iso_;
  std::mutex mutex_;  // Guards the fields up to late_.
  std::condition_variable wake_;
  Clock::time_point due_;
  // When the thread looks at due_ again by itself. It looks once before its first sleep.
  Clock::time_point asleep_until_ = Clock::time_point::min();
  bool quit_ = false;
  bool armed_ = false;
  bool late_ = false;
  bool out_of_memory_ = false;  // Only touched by the thread that has entered the isolate.
  std::thread thread_;  // Started by the first Arm.
};

struct Text {
  const uint8_t* data;
  size_t len;
  v8::MaybeLocal<v8::String> In(v8::Isolate* iso) const {
    return Str(iso, reinterpret_cast<const char*>(data), len);
  }
};

#ifdef ICHOR_WEB_CODE
#include "web-code.inc"

// The static build starts each isolate from a snapshot made by scripts/compile-web.cc. It holds
// the Web APIs only: no page, native callback or clock. The caller passes the digest of the source
// it expects, so a stale snapshot fails instead of running.
const v8::StartupData eval_blob{reinterpret_cast<const char*>(eval_code), sizeof eval_code};
const v8::StartupData session_blob{reinterpret_cast<const char*>(session_code), sizeof session_code};
#endif

}  // namespace

#include "modern.inc"

namespace {

// Both one-shot evaluations and persistent sessions call the same Web API installer.
v8::MaybeLocal<v8::Value> StartPage(v8::Isolate* iso, v8::Local<v8::Context> context, v8::Local<v8::Value> main,
                                    v8::Local<v8::String> url, v8::Local<v8::Value> expression,
                                    v8::Local<v8::Function> install_modules = {}) {
  constexpr v8::FunctionCallback callbacks[] = {Dom, RunScript, Microtasks, OnReject, CloneValue, CryptoBytes};
  v8::Local<v8::Value> args[std::size(callbacks) + 3];
  for (size_t i = 0; i < std::size(callbacks); ++i) {
    if (!v8::Function::New(context, callbacks[i]).ToLocal(&args[i])) return {};
  }
  args[std::size(callbacks)] = url;
  args[std::size(callbacks) + 1] = expression;
  args[std::size(callbacks) + 2] = install_modules.IsEmpty()
      ? v8::Local<v8::Value>(v8::Undefined(iso)) : v8::Local<v8::Value>(install_modules);
  return main.As<v8::Function>()->Call(context, v8::Undefined(iso), std::size(args), args);
}

Status Run(Host* host, v8::Local<v8::Context> context, Text web, Text url, Text expression,
           uint64_t timeout_ms) {
  v8::Isolate* iso = host->iso;
  v8::TryCatch caught(iso);
  Watchdog watchdog(iso);
  watchdog.Arm(timeout_ms);
  iso->AddNearHeapLimitCallback(Watchdog::NearHeapLimit, &watchdog);
  v8::Local<v8::String> page_url, wanted;
  v8::Local<v8::Value> main, value;
  bool ok = url.In(iso).ToLocal(&page_url) && expression.In(iso).ToLocal(&wanted);
#ifdef ICHOR_WEB_CODE
  ok = ok && context->GetDataFromSnapshotOnce<v8::Value>(0).ToLocal(&main);
#else
  v8::Local<v8::String> code;
  v8::Local<v8::Script> script;
  ok = ok && web.In(iso).ToLocal(&code) && v8::Script::Compile(context, code).ToLocal(&script) &&
       script->Run(context).ToLocal(&main);
#endif
  if (ok) ok = StartPage(iso, context, main, page_url, wanted).ToLocal(&value);
  if (!ok) value = caught.Exception();
  // String conversion can run script code, so it stays under the watchdog.
  if (!value.IsEmpty() && !iso->IsExecutionTerminating()) {
    v8::TryCatch conversion(iso);
    v8::String::Utf8Value text(iso, value);
    if (*text) ichor_live_result(host->page, Bytes(*text), text.length());
  }
  iso->RemoveNearHeapLimitCallback(Watchdog::NearHeapLimit, 0);
  Status limit = watchdog.Disarm();
  return limit != kDone ? limit : ok ? kDone : kThrew;
}

}  // namespace

extern "C" int32_t ichor_v8_run(const uint8_t* web, size_t web_len, const uint8_t* url, size_t url_len,
                                const uint8_t* expression, size_t expression_len, uint64_t page,
                                uint64_t timeout_ms) {
  StartV8();
  std::unique_ptr<v8::ArrayBuffer::Allocator> buffers(v8::ArrayBuffer::Allocator::NewDefaultAllocator());
  v8::Isolate::CreateParams params;
  params.array_buffer_allocator = buffers.get();
  params.constraints.ConfigureDefaultsFromHeapSize(0, kHeapBytes);
#ifdef ICHOR_WEB_CODE
  if (std::string_view(reinterpret_cast<const char*>(web), web_len) != eval_code_sha) return kFailed;
  params.snapshot_blob = &eval_blob;
#endif
  v8::Isolate* iso = v8::Isolate::New(params);
  if (iso == nullptr) return kFailed;
  Status status;
  {
    v8::Isolate::Scope isolate_scope(iso);
    v8::HandleScope handles(iso);
    Host host{iso, page};
    iso->SetData(0, &host);
    iso->SetMicrotasksPolicy(v8::MicrotasksPolicy::kExplicit);
    iso->SetPromiseRejectCallback(PromiseRejected);
    v8::Local<v8::Context> context = v8::Context::New(iso);
    v8::Context::Scope context_scope(context);
    status = Run(&host, context, {web, web_len}, {url, url_len}, {expression, expression_len}, timeout_ms);
  }
  iso->Dispose();
  return status;
}
