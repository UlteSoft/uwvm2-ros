/** Regression for RELEASE before VM exit. Socket closure is not process exit. */
#include <uwvm2/imported/ros/scene/driver_channel.h>
#include <atomic>
#include <cassert>
#include <chrono>
#include <sys/wait.h>
#include <thread>

namespace drivers = uwvm2::imported::ros::scene::drivers;

int main()
{
    drivers::channel channel;
    assert(!channel.wait_peer_exit());
    int fd[2], gate[2], ready[2];
    assert(!::socketpair(AF_UNIX, SOCK_SEQPACKET, 0, fd));
    int on = 1;
    assert(!::setsockopt(fd[0], SOL_SOCKET, SO_PASSCRED, &on, sizeof(on)));
    assert(!::pipe(gate) && !::pipe(ready));
    auto const child = ::fork();
    assert(child >= 0);
    if (!child)
    {
        ::close(fd[0]);
        ::close(ready[0]);
        ::close(gate[1]);
        char byte{};
        if (::read(gate[0], &byte, 1) != 1) ::_exit(2);
        ::close(fd[1]);
        if (::write(ready[1], "x", 1) != 1 || ::read(gate[0], &byte, 1) != 1) ::_exit(3);
        ::_exit(0);
    }
    ::close(fd[1]);
    ::close(gate[0]);
    ::close(ready[1]);
    assert(channel.bind(fd[0], {static_cast<std::uint64_t>(child), ::getuid(), ::getgid()}) == drivers::error::success);
    ::close(fd[0]);
    char byte{};
    assert(::write(gate[1], "x", 1) == 1 && ::read(ready[0], &byte, 1) == 1);
    assert(!channel.peer_exited());
    std::atomic_bool entered{}, returned{};
    std::thread waiter([&] {
        entered.store(true);
        assert(channel.wait_peer_exit());
        returned.store(true);
    });
    while (!entered.load()) std::this_thread::yield();
    // Test-only delay exceeds the old supervisor's close interval.
    std::this_thread::sleep_for(std::chrono::milliseconds(350));
    assert(!returned.load() && !channel.peer_exited());
    assert(::write(gate[1], "x", 1) == 1);
    waiter.join();
    assert(returned.load() && channel.peer_exited());
    int status{};
    assert(::waitpid(child, &status, 0) == child && WIFEXITED(status) && WEXITSTATUS(status) == 0);
    assert(channel.wait_peer_exit());
    channel.close();
    assert(!channel.wait_peer_exit());
    ::close(ready[0]);
    ::close(gate[1]);
}
