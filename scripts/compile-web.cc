// Build-time only. Define the bundled Web APIs and write a V8 snapshot of them, with
// the same V8 as the executable. Never run page scripts or save data from a browsing session.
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
  bool ok = false;
  {
    v8::SnapshotCreator creator(params);
    auto* iso = creator.GetIsolate();
    {
      v8::HandleScope handles(iso);
      auto context = v8::Context::New(iso);
      v8::Context::Scope active(context);
      v8::ScriptCompiler::Source code(v8::String::NewFromUtf8(iso, source.data(), v8::NewStringType::kNormal,
                                                             static_cast<int>(source.size())).ToLocalChecked());
      auto script = v8::ScriptCompiler::Compile(context, &code, v8::ScriptCompiler::kEagerCompile).ToLocalChecked();
      auto main = script->Run(context).ToLocalChecked();
      if (!main->IsFunction() || creator.AddData(context, main) != 0) return 1;
      creator.SetDefaultContext(context);
    }
    auto blob = creator.CreateBlob(v8::SnapshotCreator::FunctionCodeHandling::kKeep);
    ok = blob.raw_size > 0 && std::fwrite(blob.data, blob.raw_size, 1, stdout) == 1;
    delete[] blob.data;
  }
  v8::V8::Dispose();
  v8::V8::DisposePlatform();
  return ok ? 0 : 1;
}
