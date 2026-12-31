// Build-time only. Compile the bundled Web APIs with the same V8 and flags as
// the executable. Never run page scripts or save data from a browsing session.
#include <cstdio>
#include <memory>
#include <string>
#include "libplatform/libplatform.h"
#include "v8.h"

int main() {
  std::string source;
  char chunk[16384];
  while (size_t n = std::fread(chunk, 1, sizeof chunk, stdin)) source.append(chunk, n);
  if (std::ferror(stdin) || source.empty()) return 1;
  v8::V8::SetFlagsFromString("--no-turbofan");
  auto platform = v8::platform::NewDefaultPlatform(1);
  v8::V8::InitializePlatform(platform.get());
  v8::V8::Initialize();
  std::unique_ptr<v8::ArrayBuffer::Allocator> buffers(v8::ArrayBuffer::Allocator::NewDefaultAllocator());
  v8::Isolate::CreateParams params;
  params.array_buffer_allocator = buffers.get();
  auto* iso = v8::Isolate::New(params);
  bool ok = false;
  {
    v8::Isolate::Scope scope(iso);
    v8::HandleScope handles(iso);
    auto context = v8::Context::New(iso);
    v8::Context::Scope active(context);
    v8::ScriptCompiler::Source code(v8::String::NewFromUtf8(iso, source.data(), v8::NewStringType::kNormal,
                                                           static_cast<int>(source.size())).ToLocalChecked());
    auto script = v8::ScriptCompiler::Compile(context, &code, v8::ScriptCompiler::kEagerCompile).ToLocalChecked();
    std::unique_ptr<v8::ScriptCompiler::CachedData> compiled(
        v8::ScriptCompiler::CreateCodeCache(script->GetUnboundScript()));
    ok = compiled && compiled->length > 0 && std::fwrite(compiled->data, compiled->length, 1, stdout) == 1;
  }
  iso->Dispose();
  v8::V8::Dispose();
  v8::V8::DisposePlatform();
  return ok ? 0 : 1;
}
