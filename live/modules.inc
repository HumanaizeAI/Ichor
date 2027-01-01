// The session owns all module handles. Only V8 parses imports, links bindings and evaluates code.
struct Modules {
  struct Record {
    v8::Global<v8::Module> module;
    v8::Global<v8::Map> links;  // Specifier -> script id, filled before instantiation.
  };
  std::unordered_map<int, Record> records;
  v8::Global<v8::Function> dynamic;

  static Modules& Of(v8::Isolate* iso) { return *static_cast<Modules*>(iso->GetData(1)); }

  static void Compile(const Args& args) {
    auto* iso = args.GetIsolate();
    if (!args[0]->IsString() || !args[1]->IsString() || !args[2]->IsMap()) return;
    v8::ScriptOrigin origin(args[1], 0, 0, false, -1, {}, false, false, true);
    v8::ScriptCompiler::Source source(args[0].As<v8::String>(), origin);
    v8::Local<v8::Module> module;
    if (!v8::ScriptCompiler::CompileModule(iso, &source).ToLocal(&module)) return;
    auto requests = module->GetModuleRequests();
    if (requests->Length() > 256 || Of(iso).records.size() >= 256) {
      iso->ThrowException(v8::Exception::RangeError(v8::String::NewFromUtf8Literal(iso, "module graph too large")));
      return;
    }
    v8::Local<v8::Value> result[257];
    result[0] = v8::Integer::New(iso, module->ScriptId());
    for (int i = 0; i < requests->Length(); ++i) {
#if V8_MAJOR_VERSION >= 14
      auto request = requests->Get(i).As<v8::ModuleRequest>();
#else
      auto request = requests->Get(iso->GetCurrentContext(), i).As<v8::ModuleRequest>();
#endif
      if (request->GetImportAttributes()->Length() != 0
#if V8_MAJOR_VERSION >= 14
          || request->GetPhase() != v8::ModuleImportPhase::kEvaluation
#endif
      ) {
        iso->ThrowException(v8::Exception::TypeError(v8::String::NewFromUtf8Literal(iso, "unsupported import")));
        return;
      }
      result[i + 1] = request->GetSpecifier();
    }
    auto& record = Of(iso).records[module->ScriptId()];
    record.module.Reset(iso, module);
    record.links.Reset(iso, args[2].As<v8::Map>());
    args.GetReturnValue().Set(v8::Array::New(iso, result, requests->Length() + 1));
  }

  static v8::MaybeLocal<v8::Module> Resolve(v8::Local<v8::Context> context, v8::Local<v8::String> name,
                                            v8::Local<v8::FixedArray>, v8::Local<v8::Module> parent) {
    auto* iso = v8::Isolate::GetCurrent();
    auto& records = Of(iso).records;
    v8::Local<v8::Value> id;
    if (!records.at(parent->ScriptId()).links.Get(iso)->Get(context, name).ToLocal(&id)) return {};
    if (id->IsInt32()) {
      auto it = records.find(id.As<v8::Int32>()->Value());
      if (it != records.end()) return it->second.module.Get(iso);
    }
    iso->ThrowException(v8::Exception::TypeError(v8::String::NewFromUtf8Literal(iso, "unresolved module")));
    return {};
  }

  static void Evaluate(const Args& args) {
    auto* iso = args.GetIsolate();
    if (!args[0]->IsInt32()) return;
    auto context = iso->GetCurrentContext();
    auto& records = Of(iso).records;
    auto it = records.find(args[0].As<v8::Int32>()->Value());
    if (it == records.end()) return;
    auto module = it->second.module.Get(iso);
    if (module->GetStatus() == v8::Module::kErrored) {
      iso->ThrowException(module->GetException());
      return;
    }
    if (module->GetStatus() == v8::Module::kUninstantiated &&
        !module->InstantiateModule(context, Resolve).FromMaybe(false)) return;
    auto evaluated = module->Evaluate(context);
    if (evaluated.IsEmpty()) return;
    v8::Local<v8::Value> result[] = {evaluated.ToLocalChecked(), module->GetModuleNamespace()};
    args.GetReturnValue().Set(v8::Array::New(iso, result, 2));
  }

  static v8::MaybeLocal<v8::Promise> Import(v8::Local<v8::Context> context, v8::Local<v8::Data>,
                                            v8::Local<v8::Value> referrer, v8::Local<v8::String> name,
                                            v8::Local<v8::FixedArray> attributes) {
    auto* iso = v8::Isolate::GetCurrent();
    v8::Local<v8::Value> args[] = {referrer, name, v8::Integer::New(iso, attributes->Length())}, result;
    if (!Of(iso).dynamic.Get(iso)->Call(context, v8::Undefined(iso), 3, args).ToLocal(&result)) return {};
    return result.As<v8::Promise>();
  }

  static void Meta(v8::Local<v8::Context> context, v8::Local<v8::Module> module, v8::Local<v8::Object> meta) {
    auto* iso = v8::Isolate::GetCurrent();
    (void)meta->CreateDataProperty(context, v8::String::NewFromUtf8Literal(iso, "url"), module->GetResourceName());
  }

  static void Install(const Args& args) {
    auto* iso = args.GetIsolate();
    auto context = iso->GetCurrentContext();
    v8::Local<v8::Function> compile, evaluate;
    if (!args[0]->IsFunction() || !v8::Function::New(context, Compile).ToLocal(&compile) ||
        !v8::Function::New(context, Evaluate).ToLocal(&evaluate)) return;
    Of(iso).dynamic.Reset(iso, args[0].As<v8::Function>());
    iso->SetHostImportModuleDynamicallyCallback(Import);
    iso->SetHostInitializeImportMetaObjectCallback(Meta);
    v8::Local<v8::Value> result[] = {compile, evaluate};
    args.GetReturnValue().Set(v8::Array::New(iso, result, 2));
  }
};
