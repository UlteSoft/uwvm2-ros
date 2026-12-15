/*************************************************************
 * UlteSoft WebAssembly Virtual Machine (Version 2)          *
 * Copyright (c) 2025-present UlteSoft. All rights reserved. *
 * Licensed under the APL-2.0 License (see LICENSE file).    *
 *************************************************************/

/**
 * @file        dwarf_eh_frame_registration.h
 * @brief       Platform unwind registration declarations used by the LLVM section manager.
 * @copyright   APL-2.0 License
 */

#pragma once

#if defined(UWVM_RUNTIME_LLVM_JIT) && !defined(_WIN32) && \
    (!(defined(__arm__) || defined(__thumb__)) || defined(__ARM_DWARF_EH__)) && defined(UWVM_ROS_PAIRED_RUNTIME_HEADERS)
# include <uwvm2/runtime/compiler/llvm_jit/native_unwind_abi.h>
# if defined(__linux__) && !defined(__USING_SJLJ_EXCEPTIONS__)
#  include <pthread.h>
#  include <cstddef>
#  include <cstdint>
#  include <cstdlib>
#  include <cstring>
#  include <limits>

namespace uwvm2::runtime::compiler::llvm_jit::native_unwind_abi
{
    struct paired_libunwind_fde_cache_entry
    {
        ::std::uintptr_t mh;
        ::std::uintptr_t ip_start;
        ::std::uintptr_t ip_end;
        ::std::uintptr_t fde;
    };

    extern "C" ::pthread_rwlock_t paired_libunwind_fde_cache_lock
        __asm__("_ZN9libunwind13DwarfFDECacheINS_17LocalAddressSpaceEE5_lockE") __attribute__((weak));
    extern "C" paired_libunwind_fde_cache_entry* paired_libunwind_fde_cache_buffer
        __asm__("_ZN9libunwind13DwarfFDECacheINS_17LocalAddressSpaceEE7_bufferE") __attribute__((weak));
    extern "C" paired_libunwind_fde_cache_entry* paired_libunwind_fde_cache_buffer_used
        __asm__("_ZN9libunwind13DwarfFDECacheINS_17LocalAddressSpaceEE11_bufferUsedE") __attribute__((weak));
    extern "C" paired_libunwind_fde_cache_entry* paired_libunwind_fde_cache_buffer_end
        __asm__("_ZN9libunwind13DwarfFDECacheINS_17LocalAddressSpaceEE10_bufferEndE") __attribute__((weak));
    extern "C" paired_libunwind_fde_cache_entry paired_libunwind_fde_cache_initial_buffer[]
        __asm__("_ZN9libunwind13DwarfFDECacheINS_17LocalAddressSpaceEE14_initialBufferE") __attribute__((weak));

    // LLVM libunwind's DwarfFDECache::add calls malloc() without a NULL check when
    // dynamic FDE registrations exceed _initialBuffer[64] (e.g. 2,500+ functions in
    // Go WASIp1 AOT), immediately executing memcpy(NULL, ...) under cgroup ENOMEM.
    // Pre-reserve exact capacity with NULL checking under the cache write lock so
    // libunwind never allocates inside __register_frame and OOM fails closed cleanly.
    [[nodiscard]] inline bool ensure_paired_libunwind_fde_cache_capacity(::std::size_t min_free_slots) noexcept
    {
        if(min_free_slots == 0uz) { return true; }
        auto* const lock_ptr{&paired_libunwind_fde_cache_lock};
        auto* const buf_slot{&paired_libunwind_fde_cache_buffer};
        auto* const used_slot{&paired_libunwind_fde_cache_buffer_used};
        auto* const end_slot{&paired_libunwind_fde_cache_buffer_end};
        auto* const init_buf{paired_libunwind_fde_cache_initial_buffer};
        if(lock_ptr == nullptr || buf_slot == nullptr || used_slot == nullptr || end_slot == nullptr || init_buf == nullptr)
        {
            return true;
        }
        if(::pthread_rwlock_wrlock(lock_ptr) != 0) [[unlikely]]
        {
            return false;
        }
        auto* const cur_buf{*buf_slot};
        auto* const cur_used{*used_slot};
        auto* const cur_end{*end_slot};
        if(cur_buf == nullptr || cur_used < cur_buf || cur_end < cur_used) [[unlikely]]
        {
            static_cast<void>(::pthread_rwlock_unlock(lock_ptr));
            return false;
        }
        auto const used{static_cast<::std::size_t>(cur_used - cur_buf)};
        auto const cap{static_cast<::std::size_t>(cur_end - cur_buf)};
        if(cap - used >= min_free_slots)
        {
            static_cast<void>(::pthread_rwlock_unlock(lock_ptr));
            return true;
        }
        constexpr auto max_entries{(::std::numeric_limits<::std::size_t>::max)() / sizeof(paired_libunwind_fde_cache_entry)};
        if(min_free_slots > max_entries - used) [[unlikely]]
        {
            static_cast<void>(::pthread_rwlock_unlock(lock_ptr));
            return false;
        }
        auto const needed{used + min_free_slots};
        ::std::size_t new_cap{cap >= 64uz ? cap : 64uz};
        while(new_cap < needed)
        {
            if(new_cap > max_entries / 4uz)
            {
                new_cap = needed;
                break;
            }
            new_cap *= 4uz;
        }
        auto* const new_buf{static_cast<paired_libunwind_fde_cache_entry*>(
            ::malloc(new_cap * sizeof(paired_libunwind_fde_cache_entry)))};
        if(new_buf == nullptr) [[unlikely]]
        {
            static_cast<void>(::pthread_rwlock_unlock(lock_ptr));
            return false;
        }
        if(used != 0uz)
        {
            ::std::memcpy(new_buf, cur_buf, used * sizeof(paired_libunwind_fde_cache_entry));
        }
        if(cur_buf != init_buf)
        {
            ::free(cur_buf);
        }
        *buf_slot = new_buf;
        *used_slot = new_buf + used;
        *end_slot = new_buf + new_cap;
        static_cast<void>(::pthread_rwlock_unlock(lock_ptr));
        return true;
    }
}
# endif
#endif
