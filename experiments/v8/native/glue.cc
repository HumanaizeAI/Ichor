// Minimal C ABI over V8. Blood owns the DOM; V8 calls the three exports below.
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <cstring>
#include <memory>
#include <mutex>
#include <string>
#include <thread>

#include "libplatform/libplatform.h"
#include "v8.h"

extern "C" {
int32_t v8probe_dom_find(uint64_t dom, const uint8_t* id, size_t id_len);
int32_t v8probe_dom_text(uint64_t dom, uint32_t node, uint8_t* out, size_t cap);
int32_t v8probe_dom_set_text(uint64_t dom, uint32_t node, const uint8_t* text, size_t len);
}

namespace {

enum Status : int32_t { kValue = 0, kThrew = 1, kTimedOut = 2, kFailed = 3 };

struct Host {
  uint64_t dom;
  v8::Global<v8::ObjectTemplate> element;
};

v8::Platform* StartV8() {
  // V8 allows one initialization per process, so the platform lives until exit.
  static v8::Platform* platform = [] {
    v8::Platform* p = v8::platform::NewDefaultPlatform(1).release();
    v8::V8::InitializePlatform(p);
    v8::V8::Initialize();
    return p;
  }();
  return platform;
}

v8::Local<v8::String> Str(v8::Isolate* iso, const char* s) {
  return v8::String::NewFromUtf8(iso, s).ToLocalChecked();
}

void Throw(v8::Isolate* iso, const char* message) {
  iso->ThrowException(v8::Exception::Error(Str(iso, message)));
}

Host* HostOf(v8::Isolate* iso) { return static_cast<Host*>(iso->GetData(0)); }

uint32_t NodeOf(v8::Local<v8::Object> self) {
  return self->GetInternalField(0).As<v8::Value>().As<v8::Uint32>()->Value();
}

void GetText(const v8::FunctionCallbackInfo<v8::Value>& info) {
  v8::Isolate* iso = info.GetIsolate();
  uint32_t node = NodeOf(info.This());
  uint64_t dom = HostOf(iso)->dom;
  std::string text(256, '\0');
  auto* bytes = reinterpret_cast<uint8_t*>(text.data());
  int32_t len = v8probe_dom_text(dom, node, bytes, text.size());
  if (len > static_cast<int32_t>(text.size())) {
    text.resize(len);
    len = v8probe_dom_text(dom, node, reinterpret_cast<uint8_t*>(text.data()), text.size());
  }
  v8::Local<v8::String> value;
  if (len < 0 || !v8::String::NewFromUtf8(iso, text.data(), v8::NewStringType::kNormal, len).ToLocal(&value)) {
    return Throw(iso, "could not read node text");
  }
  info.GetReturnValue().Set(value);
}

void SetText(const v8::FunctionCallbackInfo<v8::Value>& info) {
  v8::Isolate* iso = info.GetIsolate();
  v8::String::Utf8Value text(iso, info[0]);
  if (*text == nullptr) return;  // Conversion threw or was terminated.
  if (v8probe_dom_set_text(HostOf(iso)->dom, NodeOf(info.This()),
                           reinterpret_cast<const uint8_t*>(*text), text.length()) < 0) {
    Throw(iso, "could not write node text");
  }
}

void GetElementById(const v8::FunctionCallbackInfo<v8::Value>& info) {
  v8::Isolate* iso = info.GetIsolate();
  v8::String::Utf8Value id(iso, info[0]);
  if (*id == nullptr) return;
  Host* host = HostOf(iso);
  int32_t node = v8probe_dom_find(host->dom, reinterpret_cast<const uint8_t*>(*id), id.length());
  if (node < 0) return info.GetReturnValue().SetNull();
  v8::Local<v8::Object> element;
  if (!host->element.Get(iso)->NewInstance(iso->GetCurrentContext()).ToLocal(&element)) return;
  element->SetInternalField(0, v8::Integer::NewFromUnsigned(iso, node));
  info.GetReturnValue().Set(element);
}

v8::Local<v8::Context> NewContext(v8::Isolate* iso, Host* host) {
  auto type = v8::FunctionTemplate::New(iso);
  auto element = type->InstanceTemplate();
  element->SetInternalFieldCount(1);
  // The signature makes V8 reject calls on objects that are not elements.
  auto signature = v8::Signature::New(iso, type);
  element->SetAccessorProperty(
      Str(iso, "textContent"),
      v8::FunctionTemplate::New(iso, GetText, {}, signature),
      v8::FunctionTemplate::New(iso, SetText, {}, signature));
  host->element.Reset(iso, element);

  auto document = v8::ObjectTemplate::New(iso);
  document->Set(iso, "getElementById", v8::FunctionTemplate::New(iso, GetElementById));
  auto global = v8::ObjectTemplate::New(iso);
  global->Set(iso, "document", document);
  return v8::Context::New(iso, nullptr, global);
}

// Terminates JavaScript on `iso` unless destroyed before the deadline.
class Watchdog {
 public:
  Watchdog(v8::Isolate* iso, uint32_t ms)
      : thread_([this, iso, ms] {
          std::unique_lock lock(mutex_);
          if (!wake_.wait_for(lock, std::chrono::milliseconds(ms), [this] { return done_; })) {
            fired_ = true;
            iso->TerminateExecution();
          }
        }) {}
  ~Watchdog() { Stop(); }

  bool Stop() {
    {
      std::lock_guard lock(mutex_);
      done_ = true;
    }
    wake_.notify_one();
    if (thread_.joinable()) thread_.join();
    return fired_;
  }

 private:
  std::mutex mutex_;
  std::condition_variable wake_;
  bool done_ = false;
  bool fired_ = false;
  std::thread thread_;  // Last, so the state it uses exists before it starts.
};

Status Run(v8::Isolate* iso, v8::Local<v8::Context> context, const uint8_t* source,
           size_t source_len, uint32_t deadline_ms, std::string* result) {
  v8::TryCatch caught(iso);
  Watchdog watchdog(iso, deadline_ms);
  v8::Local<v8::String> code;
  v8::Local<v8::Script> script;
  v8::Local<v8::Value> value;
  bool ok = v8::String::NewFromUtf8(iso, reinterpret_cast<const char*>(source),
                                    v8::NewStringType::kNormal, static_cast<int>(source_len))
                .ToLocal(&code) &&
            v8::Script::Compile(context, code).ToLocal(&script) &&
            script->Run(context).ToLocal(&value);
  if (ok) iso->PerformMicrotaskCheckpoint();
  // String conversion can run script code, so it stays under the watchdog.
  if (!ok) value = caught.Exception();
  if (!value.IsEmpty() && !iso->IsExecutionTerminating()) {
    v8::TryCatch conversion(iso);
    v8::String::Utf8Value text(iso, value);
    *result = *text ? std::string(*text, text.length()) : "value has no string form";
    if (!*text) ok = false;
  }
  if (watchdog.Stop()) return kTimedOut;
  return ok ? kValue : kThrew;
}

}  // namespace

extern "C" int32_t v8probe_eval(const uint8_t* source, size_t source_len, uint64_t dom,
                                uint32_t deadline_ms, uint8_t* out, size_t cap, uint32_t* out_len) {
  std::string result;
  Status status = kFailed;
  if (source_len > static_cast<size_t>(v8::String::kMaxLength)) {
    result = "script is too large";
  } else {
    StartV8();
    std::unique_ptr<v8::ArrayBuffer::Allocator> buffers(v8::ArrayBuffer::Allocator::NewDefaultAllocator());
    v8::Isolate::CreateParams params;
    params.array_buffer_allocator = buffers.get();
    v8::Isolate* iso = v8::Isolate::New(params);
    {
      v8::Isolate::Scope isolate_scope(iso);
      v8::HandleScope handles(iso);
      iso->SetMicrotasksPolicy(v8::MicrotasksPolicy::kExplicit);
      Host host{dom, {}};
      iso->SetData(0, &host);
      v8::Local<v8::Context> context = NewContext(iso, &host);
      v8::Context::Scope context_scope(context);
      status = Run(iso, context, source, source_len, deadline_ms, &result);
    }
    iso->Dispose();
  }
  if (result.size() > cap) {
    result = "result is too large";
    status = kFailed;
  }
  if (status == kTimedOut) result.clear();
  std::memcpy(out, result.data(), result.size());
  *out_len = static_cast<uint32_t>(result.size());
  return status;
}
