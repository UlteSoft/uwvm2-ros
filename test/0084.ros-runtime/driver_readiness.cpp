/** @file @brief Read-only provider wakeups on Linux. No robot or site keys. */
// Assertions also check system call results in optimized test builds.
#ifdef NDEBUG
#undef NDEBUG
#endif
#include <uwvm2/imported/ros/scene/driver_channel.h>
#include <cassert>
#include <cstdio>
#include <sys/wait.h>

namespace drivers = uwvm2::imported::ros::scene::drivers;

int main()
{
    int carrier[2], control[2];
    assert(!::socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0, carrier));
    assert(!::pipe2(control, O_CLOEXEC));
    int enabled = 1;
    for(int fd : carrier) assert(!::setsockopt(fd, SOL_SOCKET, SO_PASSCRED, &enabled, sizeof enabled));
    drivers::channel channel;
    assert(!channel.wait_io(false));
    auto peer = ::fork();
    assert(peer >= 0);
    if(!peer)
    {
        ::close(carrier[0]);
        ::close(control[1]);
        char command;
        if(::read(control[0], &command, 1) != 1 || command != 'D') ::_exit(1);
        std::array<char, 4096> buffer{};
        while(::recv(carrier[1], buffer.data(), buffer.size(), MSG_DONTWAIT) > 0) {}
        if(errno != EAGAIN || ::send(carrier[1], "ok", 2, MSG_NOSIGNAL) != 2) ::_exit(2);
        if(::read(control[0], &command, 1) != 1 || command != 'Q') ::_exit(3);
        ::_exit(0);
    }
    ::close(control[0]);
    assert(channel.bind(carrier[0], {static_cast<std::uint64_t>(peer), ::getuid(), ::getgid()}) == drivers::error::success);
    std::array<std::uint8_t, 4096> packet{};
    std::size_t used{};
    assert(channel.receive(packet, used) == drivers::error::again);
    while(::send(carrier[0], packet.data(), packet.size(), MSG_NOSIGNAL | MSG_DONTWAIT) > 0) {}
    assert(errno == EAGAIN);
    assert(::write(control[1], "D", 1) == 1);
    assert(channel.wait_io(true));
    assert(channel.wait_io(false));
    assert(channel.receive(packet, used) == drivers::error::success);
    assert(used == 2 && packet[0] == 'o' && packet[1] == 'k');
    // Keep the other socket reference open. Only the pinned process can
    // wake this wait. The wakeup itself cannot deliver another observation.
    assert(!channel.peer_exited());
    assert(::write(control[1], "Q", 1) == 1);
    assert(channel.wait_io(false));
    assert(channel.peer_exited());
    assert(channel.receive(packet, used) == drivers::error::denied);
    int status{};
    assert(::waitpid(peer, &status, 0) == peer && WIFEXITED(status) && WEXITSTATUS(status) == 0);
    channel.close();
    assert(!channel.wait_io(true));
    ::close(carrier[0]);
    ::close(carrier[1]);
    ::close(control[1]);
    std::puts("read, backpressure, peer exit and closed channel passed");
}
