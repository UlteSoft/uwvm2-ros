// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <bit>
#include <cstddef>
#include <cstdint>
#include <mutex>
#if defined(__linux__)
# include <cerrno>
# include <fcntl.h>
# include <poll.h>
# include <sys/socket.h>
# include <sys/stat.h>
#endif

namespace uwvm2::imported::wasi::wasip1::simulation_clock
{
    // Installed once by the launcher before any worker starts. The descriptor
    // is never entered in a guest fd table. A new episode needs a new process.
    namespace details
    {
        inline int descriptor{-1};
        inline bool (*wait_readable)(int) noexcept{};
        inline ::std::mutex transaction{};
        inline ::std::uint64_t last_ns{};
        inline bool failed{}, has_origin{};
        inline ::std::int64_t origin{};
    }

    [[nodiscard]] inline bool enabled() noexcept { return details::descriptor >= 0; }
    [[nodiscard]] inline ::std::int64_t system_origin() noexcept { return details::origin; }
    [[nodiscard]] inline ::std::uint64_t last_episode_ns() noexcept
    { return static_cast<::std::uint64_t>(INT64_MAX - details::origin); }
    // Configuration phase only, before constructing a broker or running guest code.
    [[nodiscard]] inline bool set_origin(::std::uint64_t value) noexcept
    {
        if(!enabled() || details::has_origin || value > INT64_MAX) { return false; }
        details::origin = static_cast<::std::int64_t>(value);
        details::has_origin = true;
        return true;
    }

#if defined(__linux__)
    [[nodiscard]] inline bool install(int fd, bool (*wait_readable)(int) noexcept) noexcept
    {
        if constexpr(::std::endian::native != ::std::endian::little) { return false; }
        if(enabled() || fd < 3 || !wait_readable) { return false; }
        int type{};
        ::socklen_t size{sizeof(type)};
        ::sockaddr_storage peer{};
        ::socklen_t peer_size{sizeof(peer)};
        struct stat socket_info{};
        if(::getsockopt(fd, SOL_SOCKET, SO_TYPE, &type, &size) || type != SOCK_SEQPACKET ||
           ::getpeername(fd, reinterpret_cast<::sockaddr*>(&peer), &peer_size) || peer.ss_family != AF_UNIX ||
           ::fstat(fd, &socket_info)) { return false; }
        for(int standard{}; standard != 3; ++standard)
        {
            struct stat info{};
            if(::fstat(standard, &info) == 0 && info.st_dev == socket_info.st_dev && info.st_ino == socket_info.st_ino) { return false; }
        }
        if(::fcntl(fd, F_SETFD, FD_CLOEXEC) < 0) { return false; }
        details::wait_readable = wait_readable;
        details::descriptor = fd;
        return true;
    }

    namespace details
    {
        // ROS interrupt waits append a line mask to each packet. All legacy
        // packets keep their original sizes. A malformed reply poisons the
        // descriptor across WASI and ROS, including unknown interrupt lines.
        [[nodiscard]] inline bool exchange(::std::uint64_t op, ::std::uint64_t deadline, ::std::uint64_t& now,
                                           ::std::uint64_t mask = 0, ::std::uint64_t* fired = nullptr) noexcept
        {
            ::std::lock_guard lock{transaction};
            if(!enabled() || failed || (deadline > last_episode_ns() && !(mask && deadline == INT64_MAX))) { return false; }
            // An interrupted transaction must never donate its reply to the next caller.
            failed = true;
            ::std::uint64_t const request[]{op, deadline, mask};
            auto const request_size{sizeof(request) - (mask ? 0 : sizeof(mask))};
            auto const response_size{request_size - sizeof(mask)};
            ::ssize_t sent{};
            do { sent = ::send(descriptor, request, request_size, MSG_NOSIGNAL | MSG_DONTWAIT); } while(sent < 0 && errno == EINTR);
            if(sent < 0 || static_cast<::std::size_t>(sent) != request_size) { return false; }
            ::std::uint64_t reply[2]{};
            for(;;)
            {
                auto const count{::recv(descriptor, reply, response_size, MSG_TRUNC | MSG_DONTWAIT)};
                if(count >= 0)
                {
                    if(static_cast<::std::size_t>(count) != response_size || reply[0] > last_episode_ns() || reply[0] < last_ns) { return false; }
                    if(mask)
                    {
                        if((reply[1] & ~mask) || reply[0] > deadline || (!reply[1] && reply[0] != deadline)) { return false; }
                    }
                    else if(reply[0] < deadline) { return false; }
                    break;
                }
                if(errno == EINTR) { continue; }
                if((errno != EAGAIN && errno != EWOULDBLOCK) || !wait_readable(descriptor)) { return false; }
            }
            if(fired) { *fired = reply[1]; }
            now = last_ns = reply[0];
            failed = false;
            return true;
        }
    }
#else
    namespace details
    {
        [[nodiscard]] inline bool exchange(::std::uint64_t, ::std::uint64_t, ::std::uint64_t&,
                                           ::std::uint64_t = 0, ::std::uint64_t* = nullptr) noexcept { return false; }
    }
#endif

    [[nodiscard]] inline bool interrupt(::std::uint64_t deadline, ::std::uint64_t mask,
                                        ::std::uint64_t& now, ::std::uint64_t& fired) noexcept
    {
        return mask && details::exchange(2, deadline, now, mask, &fired);
    }
    [[nodiscard]] inline bool read(::std::uint64_t& now) noexcept { return details::exchange(0, 0, now); }
    [[nodiscard]] inline bool wait(::std::uint64_t deadline, ::std::uint64_t& now) noexcept { return details::exchange(1, deadline, now); }
}
