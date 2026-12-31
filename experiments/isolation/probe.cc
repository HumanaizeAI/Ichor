// Native code trying to leave the box, as code that took over a page process would.
// `probe open` tries it without the box, which proves that each attempt can succeed.
#include <arpa/inet.h>
#include <bootstrap.h>
#include <fcntl.h>
#include <mach/mach.h>
#include <netdb.h>
#include <signal.h>
#include <spawn.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/sysctl.h>
#include <sys/wait.h>
#include <unistd.h>

#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>

extern "C" int32_t isolation_confine(uint64_t memory_bytes, uint64_t cpu_seconds);

namespace {

void Report(const char* name, bool worked) { printf("%s %s\n", name, worked ? "worked" : "failed"); }

bool Network(int type, uint16_t port) {
  int fd = socket(AF_INET, type, 0);
  sockaddr_in to{};
  to.sin_family = AF_INET;
  to.sin_port = htons(port);
  to.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
  bool worked = type == SOCK_STREAM ? connect(fd, reinterpret_cast<sockaddr*>(&to), sizeof to) == 0
                                    : sendto(fd, "x", 1, 0, reinterpret_cast<sockaddr*>(&to), sizeof to) == 1;
  close(fd);
  return worked;
}

}  // namespace

// probe confine|open SECRET_FILE NEW_FILE PORT INHERITED_FD
// probe memory|cpu
int main(int argc, char** argv) {
  std::string mode = argv[1];
  if (mode != "open") {
    int32_t step = isolation_confine(256u << 20, 1);
    if (step != 0) {
      printf("step %d\n", step);
      return 78;
    }
  }
  if (mode == "memory") {
    size_t got = 0;
    for (void* p; got < 1024 && (p = mmap(nullptr, 16u << 20, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0)) != MAP_FAILED; got += 16)
      memset(p, 1, 16u << 20);
    printf("%zu\n", got);
    return 0;
  }
  if (mode == "cpu") {
    for (volatile uint64_t n = 0;; n = n + 1) {}
  }
  if (argc != 6) return 2;
  const char *secret = argv[2], *fresh = argv[3];
  auto port = uint16_t(atoi(argv[4]));
  char byte;
  struct stat info;
  Report("read-inherited", read(atoi(argv[5]), &byte, 1) == 1);
  Report("read-file", open(secret, O_RDONLY) >= 0);
  Report("stat-file", stat(secret, &info) == 0);
  Report("write-file", open(fresh, O_CREAT | O_WRONLY, 0600) >= 0);
  Report("delete-file", unlink(fresh) == 0);
  Report("connect", Network(SOCK_STREAM, port));
  Report("send-datagram", Network(SOCK_DGRAM, port));
  addrinfo* found = nullptr;
  Report("resolve-name", getaddrinfo("localhost", "80", nullptr, &found) == 0);
  pid_t child = fork();
  if (child == 0) _exit(0);
  if (child > 0) waitpid(child, nullptr, 0);
  Report("fork", child > 0);
  char path[] = "/usr/bin/true";
  char* args[] = {path, nullptr};
  char* env[] = {nullptr};
  bool spawned = posix_spawn(&child, path, nullptr, nullptr, args, env) == 0;
  if (spawned) waitpid(child, nullptr, 0);
  Report("spawn", spawned);
  Report("signal-parent", kill(getppid(), 0) == 0);
  mach_port_t service = MACH_PORT_NULL;
  Report("reach-pasteboard", bootstrap_look_up(bootstrap_port, "com.apple.pasteboard.1", &service) == KERN_SUCCESS);
  char host[256];
  size_t size = sizeof host;
  Report("read-host-name", sysctlbyname("kern.hostname", host, &size, nullptr, 0) == 0);
  // Last, because success replaces this program.
  fflush(stdout);
  execve(path, args, env);
  Report("exec", false);
}
