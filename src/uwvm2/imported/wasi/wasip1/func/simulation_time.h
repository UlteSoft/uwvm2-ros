// SPDX-License-Identifier: Apache-2.0
#pragma once

// Shared by the memory32 and memory64 imports. Call only after the ordinary
// interface, operation, pointer, quota and clock-granularity checks.
UWVM_MODULE_EXPORT namespace uwvm2::imported::wasi::wasip1::func::simulation
{
    [[nodiscard]] inline bool active() noexcept { return simulation_clock::enabled(); }

    [[nodiscard]] inline abi::errno_t transport_error() noexcept
    { return environment::host_wait_cancelled() ? abi::errno_t::ecanceled : abi::errno_t::eio; }

    template<typename Memory, typename Pointer, typename Value>
    inline void store(Memory& linear, Pointer offset, Value value) noexcept
    {
        if constexpr(sizeof(Pointer) == 4u) { memory::store_basic_wasm_type_to_memory_wasm32_unchecked_unlocked(linear, offset, value); }
        else { memory::store_basic_wasm_type_to_memory_wasm64_unchecked_unlocked(linear, offset, value); }
    }

    template<typename Memory, typename Pointer>
    [[nodiscard]] inline abi::errno_t clock(Memory& linear, Pointer out, unsigned id, ::std::uint64_t granularity, bool resolution) noexcept
    {
        if(id >= 2u) { return abi::errno_t::enotsup; }
        if(!granularity) { return abi::errno_t::enotcapable; }
        ::std::uint64_t value{granularity};
        if(!resolution)
        {
            if(!simulation_clock::read(value)) { return transport_error(); }
            if(id == 0u) { value += static_cast<::std::uint64_t>(simulation_clock::system_origin()); }
            value -= value % granularity;
        }
        ::uwvm2::runtime::checkpoint::host_memory_phase::scope phase{true};
        [[maybe_unused]] auto const guard{memory::lock_memory(linear)};
        store(linear, out, value);
        return abi::errno_t::esuccess;
    }

    template<typename Subscriptions, typename Memory, typename Pointer>
    [[nodiscard]] inline abi::errno_t poll(Subscriptions& subscriptions, ::std::uint64_t limit, Memory& linear, Pointer out, Pointer nevents) noexcept
    {
        // The caller has validated every subscription and rounded each
        // timeout up. Relative timers share one start sample, even at t=0.
        ::std::uint64_t now{};
        if(!simulation_clock::read(now)) { return transport_error(); }
        ::std::uint64_t first{INT64_MAX};
        for(auto& sub : subscriptions)
        {
            auto& timer{sub.u.u.clock};
            auto const timeout{static_cast<::std::uint64_t>(timer.timeout)};
            if(timeout > INT64_MAX) { return abi::errno_t::eoverflow; }
            auto deadline{timeout};
            if(static_cast<unsigned>(timer.flags) == 0u)
            {
                if(timeout > simulation_clock::last_episode_ns() - now) { return abi::errno_t::eoverflow; }
                deadline += now;
            }
            else if(static_cast<unsigned>(timer.id) == 0u)
            {
                // Absolute realtime stamps are rounded in the realtime domain
                // before comparison with monotonic and relative subscriptions.
                auto const bias{static_cast<::std::uint64_t>(simulation_clock::system_origin())};
                deadline = timeout > bias ? timeout - bias : 0u;
            }
            if(deadline > simulation_clock::last_episode_ns()) { return abi::errno_t::eoverflow; }
            if(deadline > now && deadline - now > limit)
            {
                ::uwvm2::utils::control::host_diagnostics::limited("poll-wait-ns", false);
                return abi::errno_t::eagain;
            }
            if(deadline < first) { first = deadline; }
            timer.timeout = static_cast<decltype(timer.timeout)>(deadline);
        }
        // Hold no guest memory lock while the world is paused.
        if(first > now && !simulation_clock::wait(first, now)) { return transport_error(); }

        ::uwvm2::runtime::checkpoint::host_memory_phase::scope phase{true};
        [[maybe_unused]] auto const guard{memory::lock_memory(linear)};
        Pointer count{};
        for(auto const& sub : subscriptions)
        {
            if(static_cast<::std::uint64_t>(sub.u.u.clock.timeout) > now) { continue; }
            // WASIp1 event_t is 32 bytes on both ABIs. Zero success, CLOCK,
            // the unused fd_readwrite union and padding explicitly.
            static_assert(static_cast<unsigned>(abi::errno_t::esuccess) == 0u && static_cast<unsigned>(abi::eventtype_t::eventtype_clock) == 0u);
            auto const address{out + count * 32u};
            store(linear, address, static_cast<::std::uint64_t>(sub.userdata));
            for(unsigned i{8u}; i < 32u; i += 8u) { store(linear, address + i, ::std::uint64_t{}); }
            ++count;
        }
        store(linear, nevents, count);
        return abi::errno_t::esuccess;
    }
}
