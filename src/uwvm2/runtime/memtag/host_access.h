// Checked host buffers retain the complete guest pointer until range/tag proof.
#pragma once
#ifndef UWVM_MODULE
# include <atomic>
# include <cstddef>
# include <cstdint>
# include <cstring>
# include <limits>
# include <span>
# include <type_traits>
# include <utility>
# include "bridge.h"
#endif
#ifndef UWVM_MODULE_EXPORT
# define UWVM_MODULE_EXPORT
#endif
UWVM_MODULE_EXPORT namespace uwvm2::runtime::memtag
{
    // The callback runs while the actual owner is pinned. No raw host pointer
    // may escape it. The same complete-range proof precedes reads and writes.
    template<typename Memory,typename Function>
    [[nodiscard]] inline ::uwvm2::extension::memtag::access_result with_host_access(
        Memory const& memory,::std::uint64_t raw_pointer,::std::uint64_t bytes,Function&& function) noexcept
    {
        namespace mt=::uwvm2::extension::memtag;
        static_assert(::std::is_nothrow_invocable_r_v<void,Function,::std::span<::std::byte>>);
        if(!memory.memtag_shadow.ignored_bits())
        {
            constexpr auto max_size{static_cast<::std::uint64_t>((::std::numeric_limits<::std::size_t>::max)())};
            if(raw_pointer>max_size || bytes>max_size-raw_pointer) [[unlikely]]
            { return mt::access_result{.error=mt::access_error::out_of_bounds,.address=raw_pointer}; }
            auto const offset{static_cast<::std::size_t>(raw_pointer)};
            auto const count{static_cast<::std::size_t>(bytes)};
            auto const end{offset+count};
            return details::with_snapshot(memory,[&](::std::span<::std::byte> data) noexcept
            {
                if(end>data.size()) [[unlikely]]
                { return mt::access_result{.error=mt::access_error::out_of_bounds,.address=raw_pointer}; }
                ::std::forward<Function>(function)(::std::span<::std::byte>{data.data()+offset,count});
                return mt::access_result{.address=raw_pointer};
            });
        }
        auto dispatch{[&]<typename Address>() noexcept
        {
            if constexpr(!::std::is_same_v<Address,::std::uint64_t>)
            {
                if(raw_pointer>(::std::numeric_limits<Address>::max)()) [[unlikely]]
                { return mt::access_result{.error=mt::access_error::out_of_bounds,.address=raw_pointer}; }
            }
            if(memory.memtag_shadow.shared())
            { return with_checked_access<Address,true>(memory,static_cast<Address>(raw_pointer),0u,bytes,::std::forward<Function>(function)); }
            return with_checked_access<Address,false>(memory,static_cast<Address>(raw_pointer),0u,bytes,::std::forward<Function>(function));
        }};
        auto const width{memory.memtag_shadow.width()};
        if(width==mt::address_width::i32)
        { return dispatch.template operator()<::std::uint32_t>(); }
        if(width==mt::address_width::i64)
        { return dispatch.template operator()<::std::uint64_t>(); }
        return {.error=mt::access_error::memory_not_representable};
    }

    template<typename Memory>
    [[nodiscard]] inline ::uwvm2::extension::memtag::access_result check_host_access(
        Memory const& memory,::std::uint64_t raw_pointer,::std::uint64_t bytes) noexcept
    { return with_host_access(memory,raw_pointer,bytes,[](::std::span<::std::byte>) noexcept {}); }

    // Shared guest bytes use atomic byte transport, like shared interpreter
    // accesses. This is not a promise of a multi-byte atomic snapshot.
    template<bool Write>
    inline void copy_shared_bytes(::std::byte* guest,void* host,::std::size_t bytes) noexcept
    {
        if(!bytes) { return; }
        auto* native{static_cast<::std::byte*>(host)};
        auto const copy_1 = [](::std::byte* g,::std::byte* h) noexcept
        {
            ::std::atomic_ref<::std::byte> cell{*g};
            if constexpr(Write) { cell.store(*h,::std::memory_order_relaxed); }
            else { *h=cell.load(::std::memory_order_relaxed); }
        };
        auto const copy_2 = [](::std::byte* g,::std::byte* h) noexcept
        {
            if constexpr(Write)
            {
                auto const b0{h[0]};
                auto const b1{h[1]};
                ::std::atomic_ref<::std::byte>{g[0]}.store(b0,::std::memory_order_relaxed);
                ::std::atomic_ref<::std::byte>{g[1]}.store(b1,::std::memory_order_relaxed);
            }
            else
            {
                auto const b0{::std::atomic_ref<::std::byte>{g[0]}.load(::std::memory_order_relaxed)};
                auto const b1{::std::atomic_ref<::std::byte>{g[1]}.load(::std::memory_order_relaxed)};
                h[0]=b0;
                h[1]=b1;
            }
        };
        auto const copy_4 = [](::std::byte* g,::std::byte* h) noexcept
        {
            if constexpr(Write)
            {
                auto const b0{h[0]};
                auto const b1{h[1]};
                auto const b2{h[2]};
                auto const b3{h[3]};
                ::std::atomic_ref<::std::byte>{g[0]}.store(b0,::std::memory_order_relaxed);
                ::std::atomic_ref<::std::byte>{g[1]}.store(b1,::std::memory_order_relaxed);
                ::std::atomic_ref<::std::byte>{g[2]}.store(b2,::std::memory_order_relaxed);
                ::std::atomic_ref<::std::byte>{g[3]}.store(b3,::std::memory_order_relaxed);
            }
            else
            {
                auto const b0{::std::atomic_ref<::std::byte>{g[0]}.load(::std::memory_order_relaxed)};
                auto const b1{::std::atomic_ref<::std::byte>{g[1]}.load(::std::memory_order_relaxed)};
                auto const b2{::std::atomic_ref<::std::byte>{g[2]}.load(::std::memory_order_relaxed)};
                auto const b3{::std::atomic_ref<::std::byte>{g[3]}.load(::std::memory_order_relaxed)};
                h[0]=b0;
                h[1]=b1;
                h[2]=b2;
                h[3]=b3;
            }
        };
        auto const copy_8 = [](::std::byte* g,::std::byte* h) noexcept
        {
            if constexpr(Write)
            {
                auto const b0{h[0]};
                auto const b1{h[1]};
                auto const b2{h[2]};
                auto const b3{h[3]};
                auto const b4{h[4]};
                auto const b5{h[5]};
                auto const b6{h[6]};
                auto const b7{h[7]};
                ::std::atomic_ref<::std::byte>{g[0]}.store(b0,::std::memory_order_relaxed);
                ::std::atomic_ref<::std::byte>{g[1]}.store(b1,::std::memory_order_relaxed);
                ::std::atomic_ref<::std::byte>{g[2]}.store(b2,::std::memory_order_relaxed);
                ::std::atomic_ref<::std::byte>{g[3]}.store(b3,::std::memory_order_relaxed);
                ::std::atomic_ref<::std::byte>{g[4]}.store(b4,::std::memory_order_relaxed);
                ::std::atomic_ref<::std::byte>{g[5]}.store(b5,::std::memory_order_relaxed);
                ::std::atomic_ref<::std::byte>{g[6]}.store(b6,::std::memory_order_relaxed);
                ::std::atomic_ref<::std::byte>{g[7]}.store(b7,::std::memory_order_relaxed);
            }
            else
            {
                auto const b0{::std::atomic_ref<::std::byte>{g[0]}.load(::std::memory_order_relaxed)};
                auto const b1{::std::atomic_ref<::std::byte>{g[1]}.load(::std::memory_order_relaxed)};
                auto const b2{::std::atomic_ref<::std::byte>{g[2]}.load(::std::memory_order_relaxed)};
                auto const b3{::std::atomic_ref<::std::byte>{g[3]}.load(::std::memory_order_relaxed)};
                auto const b4{::std::atomic_ref<::std::byte>{g[4]}.load(::std::memory_order_relaxed)};
                auto const b5{::std::atomic_ref<::std::byte>{g[5]}.load(::std::memory_order_relaxed)};
                auto const b6{::std::atomic_ref<::std::byte>{g[6]}.load(::std::memory_order_relaxed)};
                auto const b7{::std::atomic_ref<::std::byte>{g[7]}.load(::std::memory_order_relaxed)};
                h[0]=b0;
                h[1]=b1;
                h[2]=b2;
                h[3]=b3;
                h[4]=b4;
                h[5]=b5;
                h[6]=b6;
                h[7]=b7;
            }
        };
        // Unroll the loop without widening an atomic access or reading past the range.
        for(; bytes>=32u; guest+=32u,native+=32u,bytes-=32u)
        {
            copy_8(guest,native);
            copy_8(guest+8u,native+8u);
            copy_8(guest+16u,native+16u);
            copy_8(guest+24u,native+24u);
        }
        if(bytes&16u)
        {
            copy_8(guest,native);
            copy_8(guest+8u,native+8u);
            guest+=16u;
            native+=16u;
        }
        if(bytes&8u)
        {
            copy_8(guest,native);
            guest+=8u;
            native+=8u;
        }
        if(!(bytes&7u)) { return; }
        if(bytes&4u)
        {
            copy_4(guest,native);
            guest+=4u;
            native+=4u;
        }
        if(bytes&2u)
        {
            copy_2(guest,native);
            guest+=2u;
            native+=2u;
        }
        if(bytes&1u) { copy_1(guest,native); }
    }

    template<bool Write,bool Shared>
    inline void copy_host_bytes(::std::byte* guest,void* host,::std::size_t bytes) noexcept
    {
        if constexpr(Shared) { copy_shared_bytes<Write>(guest,host,bytes); }
        else if constexpr(Write) { ::std::memcpy(guest,host,bytes); }
        else { ::std::memcpy(host,guest,bytes); }
    }

    template<bool Write,typename Memory>
    [[nodiscard]] inline ::uwvm2::extension::memtag::access_result copy_unmasked_host_access(
        Memory const& memory,::std::uint64_t raw_pointer,void* host,::std::size_t bytes,bool declared_shared=false) noexcept
    {
        namespace mt=::uwvm2::extension::memtag;
        constexpr auto max_size{static_cast<::std::uint64_t>((::std::numeric_limits<::std::size_t>::max)())};
        if(raw_pointer>max_size || bytes>max_size-raw_pointer) [[unlikely]]
        { return mt::access_result{.error=mt::access_error::out_of_bounds,.address=raw_pointer}; }
        auto const offset{static_cast<::std::size_t>(raw_pointer)};
        auto const end{offset+bytes};
        return details::with_snapshot(memory,[&](::std::span<::std::byte> data) noexcept
        {
            if(end>data.size()) [[unlikely]]
            { return mt::access_result{.error=mt::access_error::out_of_bounds,.address=raw_pointer}; }
            if(bytes)
            {
                if(declared_shared || memory.memtag_shadow.shared())
                { copy_host_bytes<Write,true>(data.data()+offset,host,bytes); }
                else { copy_host_bytes<Write,false>(data.data()+offset,host,bytes); }
            }
            return mt::access_result{.address=raw_pointer};
        });
    }

    template<bool Write,typename Memory>
    [[nodiscard]] inline ::uwvm2::extension::memtag::access_result copy_masked_host_access(
        Memory const& memory,::std::uint64_t raw_pointer,void* host,::std::size_t bytes,bool declared_shared=false) noexcept
    {
        namespace mt=::uwvm2::extension::memtag;
        auto dispatch{[&]<typename Address>() noexcept
        {
            if constexpr(!::std::is_same_v<Address,::std::uint64_t>)
            {
                if(raw_pointer>(::std::numeric_limits<Address>::max)()) [[unlikely]]
                { return mt::access_result{.error=mt::access_error::out_of_bounds,.address=raw_pointer}; }
            }
            if(!bytes)
            {
                auto const empty{[](::std::span<::std::byte>) noexcept {}};
                if(memory.memtag_shadow.shared())
                { return with_checked_access<Address,true>(memory,static_cast<Address>(raw_pointer),0u,0u,empty); }
                return with_checked_access<Address,false>(memory,static_cast<Address>(raw_pointer),0u,0u,empty);
            }
            if(memory.memtag_shadow.shared())
            {
                return with_checked_access<Address,true>(memory,static_cast<Address>(raw_pointer),0u,bytes,
                    [host](::std::span<::std::byte> data) noexcept
                    { copy_host_bytes<Write,true>(data.data(),host,data.size()); });
            }
            if(declared_shared)
            {
                return with_checked_access<Address,false>(memory,static_cast<Address>(raw_pointer),0u,bytes,
                    [host](::std::span<::std::byte> data) noexcept
                    { copy_host_bytes<Write,true>(data.data(),host,data.size()); });
            }
            return with_checked_access<Address,false>(memory,static_cast<Address>(raw_pointer),0u,bytes,
                [host](::std::span<::std::byte> data) noexcept
                { copy_host_bytes<Write,false>(data.data(),host,data.size()); });
        }};
        auto const width{memory.memtag_shadow.width()};
        if(width==mt::address_width::i32) { return dispatch.template operator()<::std::uint32_t>(); }
        if(width==mt::address_width::i64) { return dispatch.template operator()<::std::uint64_t>(); }
        return {.error=mt::access_error::memory_not_representable};
    }

    template<bool Write,typename Memory>
    [[nodiscard]] inline ::uwvm2::extension::memtag::access_result copy_host_access(
        Memory const& memory,::std::uint64_t raw_pointer,void* host,::std::size_t bytes,bool declared_shared=false) noexcept
    {
        if(bytes && host==nullptr) [[unlikely]]
        { return {.error=::uwvm2::extension::memtag::access_error::out_of_bounds}; }
        if(!memory.memtag_shadow.ignored_bits())
        { return copy_unmasked_host_access<Write>(memory,raw_pointer,host,bytes,declared_shared); }
        return copy_masked_host_access<Write>(memory,raw_pointer,host,bytes,declared_shared);
    }
}
