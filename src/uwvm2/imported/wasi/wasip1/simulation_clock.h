// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <bit>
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
        inline bool failed{};
    }

    [[nodiscard]] inline bool enabled() noexcept { return details::descriptor >= 0; }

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
        // One request packet (operation, absolute_ns) and one response packet
        // (committed_ns), all little endian. Keep the transaction serialized
        // across WASI and ROS. No fallback to a host clock after transport loss.
        [[nodiscard]] inline bool exchange(::std::uint64_t op, ::std::uint64_t deadline, ::std::uint64_t& now) noexcept
        {
            ::std::lock_guard lock{transaction};
            if(!enabled() || failed || deadline > INT64_MAX) { return false; }
            // An interrupted transaction must never donate its reply to the next caller.
            failed = true;
            ::std::uint64_t const request[]{op, deadline};
            ::ssize_t sent{};
            do { sent = ::send(descriptor, request, sizeof(request), MSG_NOSIGNAL | MSG_DONTWAIT); } while(sent < 0 && errno == EINTR);
            if(sent != sizeof(request)) { return false; }
            ::std::uint64_t reply{};
            for(;;)
            {
                auto const count{::recv(descriptor, &reply, sizeof(reply), MSG_TRUNC | MSG_DONTWAIT)};
                if(count >= 0)
                {
                    if(count != sizeof(reply) || reply > INT64_MAX || reply < last_ns || reply < deadline) { return false; }
                    break;
                }
                if(errno == EINTR) { continue; }
                if((errno != EAGAIN && errno != EWOULDBLOCK) || !wait_readable(descriptor)) { return false; }
            }
            now = last_ns = reply;
            failed = false;
            return true;
        }
    }
#else
    namespace details
    {
        [[nodiscard]] inline bool exchange(::std::uint64_t, ::std::uint64_t, ::std::uint64_t&) noexcept { return false; }
    }
#endif

    [[nodiscard]] inline bool read(::std::uint64_t& now) noexcept { return details::exchange(0, 0, now); }
    [[nodiscard]] inline bool wait(::std::uint64_t deadline, ::std::uint64_t& now) noexcept { return details::exchange(1, deadline, now); }
}
