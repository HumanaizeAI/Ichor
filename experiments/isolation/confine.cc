// Gives up this process's access to the machine, for good. Knows nothing about V8 or pages.
#include <cstdint>

#if defined(__APPLE__) && !defined(ISOLATION_OTHER_SYSTEM)
#include <arpa/inet.h>
#include <cerrno>
#include <fcntl.h>
#include <libproc.h>
#include <mach/mach.h>
#include <sandbox.h>
#include <spawn.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>

#include <vector>

namespace {

// Deny everything. V8's allocator needs the page size, and nothing else was needed.
constexpr char kProfile[] =
    "(version 1)(deny default)"
    "(allow sysctl-read (sysctl-name \"hw.pagesize\" \"hw.pagesize_compat\" \"vm.pagesize\"))";

// Everything but the three standard streams. False if the list cannot be read or a file stays open.
bool CloseInherited() {
  for (int pass = 0; pass < 2; ++pass) {
    int bytes = proc_pidinfo(getpid(), PROC_PIDLISTFDS, 0, nullptr, 0);
    if (bytes <= 0) return false;
    std::vector<proc_fdinfo> open(bytes / sizeof(proc_fdinfo) + 16);
    bytes = proc_pidinfo(getpid(), PROC_PIDLISTFDS, 0, open.data(), int(open.size() * sizeof(proc_fdinfo)));
    if (bytes <= 0) return false;
    bool extra = false;
    for (size_t i = 0; i < bytes / sizeof(proc_fdinfo); ++i) {
      if (open[i].proc_fd <= 2) continue;
      extra = true;
      close(open[i].proc_fd);
    }
    if (!extra) return true;
  }
  return false;
}

bool Limit(int what, rlim_t value) {
  rlimit want{value, value}, got{};
  return setrlimit(what, &want) == 0 && getrlimit(what, &got) == 0 && got.rlim_cur == value && got.rlim_max == value;
}

bool Refused(int result) { return result == -1 && errno == EPERM; }

// The profile language is not a public contract, so what it blocks is tried instead of assumed.
bool Sealed() {
  if (!Refused(open("/", O_RDONLY)) || !Refused(open("/dev/null", O_WRONLY))) return false;
  int fd = socket(AF_INET, SOCK_STREAM, 0);
  if (fd >= 0) {
    sockaddr_in to{};
    to.sin_family = AF_INET;
    to.sin_port = htons(9);
    to.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    bool refused = Refused(connect(fd, reinterpret_cast<sockaddr*>(&to), sizeof to));
    to.sin_port = 0;
    refused = refused && Refused(bind(fd, reinterpret_cast<sockaddr*>(&to), sizeof to));
    close(fd);
    if (!refused) return false;
  }
  pid_t child = fork();
  if (child == 0) _exit(0);
  if (child > 0) waitpid(child, nullptr, 0);
  if (!Refused(child)) return false;
  char path[] = "/usr/bin/true";
  char* argv[] = {path, nullptr};
  char* env[] = {nullptr};
  if (posix_spawn(&child, path, nullptr, nullptr, argv, env) == 0) {
    waitpid(child, nullptr, 0);
    return false;
  }
  return true;
}

}  // namespace

// Returns 0 once every restriction is in place and was seen to work. Otherwise the number of the
// step that failed, and the caller must end the process. None of it can be undone.
extern "C" int32_t isolation_confine(uint64_t memory_bytes, uint64_t cpu_seconds) {
  if (memory_bytes == 0 || cpu_seconds == 0) return 1;
  if (!CloseInherited()) return 2;
  char* reason = nullptr;
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
  if (sandbox_init(kProfile, 0, &reason) != 0) return 3;
#pragma clang diagnostic pop
  if (!Sealed()) return 4;

  // The kernel refuses a limit below the size in use, and every process starts with the large shared
  // region mapped. So the limit is the current size plus what the page may add.
  mach_task_basic_info info{};
  mach_msg_type_number_t count = MACH_TASK_BASIC_INFO_COUNT;
  if (task_info(mach_task_self(), MACH_TASK_BASIC_INFO, reinterpret_cast<task_info_t>(&info), &count) != KERN_SUCCESS) return 5;
  if (memory_bytes > UINT64_MAX / 4 || !Limit(RLIMIT_AS, info.virtual_size + memory_bytes)) return 6;
  // Only a signal, which native code could ignore. It is for a page process whose parent died.
  if (!Limit(RLIMIT_CPU, cpu_seconds)) return 7;
  // Also refused by the profile. These hold even if it has a gap.
  if (!Limit(RLIMIT_NOFILE, 0) || !Limit(RLIMIT_NPROC, 0)) return 8;
  if (!Limit(RLIMIT_FSIZE, 0) || !Limit(RLIMIT_CORE, 0)) return 9;
  return 0;
}

#else

// No other system has an implementation that was tested, so none may run a page.
extern "C" int32_t isolation_confine(uint64_t, uint64_t) { return 100; }

#endif
