/** @file @brief Compare the old retry delay with event-driven receive.
 * Linux socket and pidfd only. No TLS, guest execution or physical driver.
 * Each round includes an idle period followed by a paced, read-only stream.
 */
// Assertions also check system call results in optimized test builds.
#ifdef NDEBUG
#undef NDEBUG
#endif
#include <uwvm2/imported/ros/scene/driver_channel.h>
#include <algorithm>
#include <array>
#include <cassert>
#include <chrono>
#include <cinttypes>
#include <cstdio>
#include <cstdlib>
#include <thread>
#include <time.h>

namespace drivers = uwvm2::imported::ros::scene::drivers;
static std::uint64_t now(clockid_t clock)
{
    timespec ts{};
    if(::clock_gettime(clock, &ts)) std::abort();
    return std::uint64_t(ts.tv_sec) * 1000000000 + ts.tv_nsec;
}

static void round_trip(bool event, unsigned run)
{
    constexpr std::size_t count = 512;
    std::array<std::uint64_t, count> elapsed{};
    int carrier[2];
    assert(!::socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0, carrier));
    int enabled = 1;
    for(int fd : carrier) assert(!::setsockopt(fd, SOL_SOCKET, SO_PASSCRED, &enabled, sizeof enabled));
    drivers::channel channel;
    drivers::credentials peer{static_cast<std::uint64_t>(::getpid()), ::getuid(), ::getgid()};
    assert(channel.bind(carrier[0], peer) == drivers::error::success);
    std::thread client{[&] {
        std::this_thread::sleep_for(std::chrono::milliseconds(200));
        for(std::size_t i{}; i != count; ++i)
        {
            std::this_thread::sleep_for(std::chrono::microseconds(100));
            std::uint8_t value = static_cast<std::uint8_t>(i), reply{};
            auto const start = now(CLOCK_MONOTONIC);
            assert(::send(carrier[1], &value, 1, MSG_NOSIGNAL) == 1);
            assert(::recv(carrier[1], &reply, 1, 0) == 1 && value == reply);
            elapsed[i] = now(CLOCK_MONOTONIC) - start;
        }
    }};
    std::array<std::uint8_t, 16> packet{};
    unsigned retries{};
    auto const start = now(CLOCK_THREAD_CPUTIME_ID);
    for(std::size_t i{}; i != count;)
    {
        std::size_t used{};
        auto result = channel.receive(packet, used);
        if(result == drivers::error::again)
        {
            ++retries;
            if(event) { assert(channel.wait_io(false)); }
            else std::this_thread::sleep_for(std::chrono::microseconds(50));
            continue;
        }
        assert(result == drivers::error::success && used == 1 && packet[0] == static_cast<std::uint8_t>(i));
        assert(::send(carrier[0], packet.data(), used, MSG_NOSIGNAL) == 1);
        ++i;
    }
    auto const cpu = now(CLOCK_THREAD_CPUTIME_ID) - start;
    client.join();
    channel.close();
    ::close(carrier[0]);
    ::close(carrier[1]);
    std::sort(elapsed.begin(), elapsed.end());
    std::printf("%u,%s,%u,%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%" PRIu64 "\n",
                run, event ? "event" : "sleep", retries, cpu, elapsed[count/2-1],
                elapsed[(count*95+99)/100-1], elapsed.back());
}

int main()
{
    std::puts("round,mode,retries,receiver_cpu_ns,median_rtt_ns,p95_rtt_ns,max_rtt_ns");
    for(unsigned run{}; run != 8; ++run)
    {
        round_trip(run % 2, run);
        round_trip(!(run % 2), run);
    }
}
