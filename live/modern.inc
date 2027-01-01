// Native callbacks for modern.js. Neither callback is installed on the global object.
#ifdef __APPLE__
#include <CommonCrypto/CommonDigest.h>
#else
#include <openssl/evp.h>
#include <openssl/rand.h>
#endif
#include <cstring>
#include <vector>

namespace {

class CloneDelegate final : public v8::ValueSerializer::Delegate {
 public:
  explicit CloneDelegate(const Args& info)
      : iso(info.GetIsolate()), error(info[2]), event_target(info[3].As<v8::Object>()) {}

  void ThrowDataCloneError(v8::Local<v8::String>) override { iso->ThrowException(error); }
  bool HasCustomHostObject(v8::Isolate*) override { return true; }
  v8::Maybe<bool> IsHostObject(v8::Isolate*, v8::Local<v8::Object> object) override {
    return object->InstanceOf(iso->GetCurrentContext(), event_target);
  }
  v8::Maybe<bool> WriteHostObject(v8::Isolate*, v8::Local<v8::Object>) override {
    iso->ThrowException(error);
    return v8::Nothing<bool>();
  }
  void* ReallocateBufferMemory(void* old, size_t size, size_t* actual) override {
    return size > kHeapBytes ? nullptr : Delegate::ReallocateBufferMemory(old, size, actual);
  }

 private:
  v8::Isolate* iso;
  v8::Local<v8::Value> error;
  v8::Local<v8::Object> event_target;
};

void CloneValue(const Args& info) {
  auto* iso = info.GetIsolate();
  auto context = iso->GetCurrentContext();
  CloneDelegate delegate(info);
  v8::ValueSerializer writer(iso, &delegate);
  auto list = info[1].As<v8::Array>();
  std::vector<v8::Local<v8::ArrayBuffer>> transfers;
  for (uint32_t i = 0; i < list->Length(); ++i) {
    v8::Local<v8::Value> entry;
    if (!list->Get(context, i).ToLocal(&entry)) return;
    if (!entry->IsArrayBuffer() || !entry.As<v8::ArrayBuffer>()->IsDetachable() ||
        entry.As<v8::ArrayBuffer>()->WasDetached()) {
      iso->ThrowException(info[2]);
      return;
    }
    transfers.push_back(entry.As<v8::ArrayBuffer>());
    writer.TransferArrayBuffer(i, transfers.back());
  }
  writer.WriteHeader();
  if (!writer.WriteValue(context, info[0]).FromMaybe(false)) return;
  auto [data, len] = writer.Release();
  std::unique_ptr<uint8_t, decltype(&std::free)> owned(data, std::free);
  v8::ValueDeserializer reader(iso, data, len);
  // Getters can detach a buffer during serialization. Check the entire list
  // before detaching anything here.
  for (uint32_t i = 0; i < transfers.size(); ++i) {
    auto buffer = transfers[i];
    if (buffer->WasDetached()) {
      iso->ThrowException(info[2]);
      return;
    }
    reader.TransferArrayBuffer(i, v8::ArrayBuffer::New(iso, buffer->GetBackingStore()));
  }
  v8::Local<v8::Value> result;
  if (!reader.ReadHeader(context).FromMaybe(false) || !reader.ReadValue(context).ToLocal(&result)) return;
  for (auto buffer : transfers) {
    if (!buffer->Detach({}).FromMaybe(false)) return;
  }
  info.GetReturnValue().Set(result);
}

void CryptoBytes(const Args& info) {
  auto* iso = info.GetIsolate();
  if (!info.Length()) {
    auto result = v8::ArrayBuffer::New(iso, 16);
#ifdef __APPLE__
    arc4random_buf(result->Data(), 16);
#else
    if (RAND_bytes(static_cast<unsigned char*>(result->Data()), 16) != 1) return;
#endif
    info.GetReturnValue().Set(result);
    return;
  }

  auto invalid = [&] {
    iso->ThrowException(v8::Exception::TypeError(v8::String::NewFromUtf8Literal(iso, "expected a BufferSource")));
  };
  v8::Local<v8::ArrayBuffer> buffer;
  size_t offset = 0, len;
  if (info[1]->IsArrayBufferView()) {
    auto view = info[1].As<v8::ArrayBufferView>();
    buffer = view->Buffer();
    offset = view->ByteOffset();
    len = view->ByteLength();
  } else if (info[1]->IsArrayBuffer()) {
    buffer = info[1].As<v8::ArrayBuffer>();
    len = buffer->ByteLength();
  } else {
    return invalid();
  }
  if (buffer->IsSharedArrayBuffer() || buffer->IsResizableByUserJavaScript() || len > UINT32_MAX) return invalid();
  const auto* data = len ? static_cast<const uint8_t*>(buffer->Data()) + offset : Bytes("");
  if (!info[0]->IsInt32()) return invalid();
  const int algorithm = info[0].As<v8::Int32>()->Value();
  uint8_t out[64];
  unsigned int size = 0;
#ifdef __APPLE__
  const auto count = static_cast<CC_LONG>(len);
  switch (algorithm) {
    case 1: if (CC_SHA1(data, count, out)) size = CC_SHA1_DIGEST_LENGTH; break;
    case 256: if (CC_SHA256(data, count, out)) size = CC_SHA256_DIGEST_LENGTH; break;
    case 384: if (CC_SHA384(data, count, out)) size = CC_SHA384_DIGEST_LENGTH; break;
    case 512: if (CC_SHA512(data, count, out)) size = CC_SHA512_DIGEST_LENGTH; break;
  }
#else
  const EVP_MD* md;
  switch (algorithm) {
    case 1: md = EVP_sha1(); break;
    case 256: md = EVP_sha256(); break;
    case 384: md = EVP_sha384(); break;
    case 512: md = EVP_sha512(); break;
    default: return;
  }
  if (!EVP_Digest(data, len, out, &size, md, nullptr)) return;
#endif
  if (!size) return;
  auto result = v8::ArrayBuffer::New(iso, size);
  std::memcpy(result->Data(), out, size);
  info.GetReturnValue().Set(result);
}

}  // namespace
