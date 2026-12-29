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
namespace uwvm2::runtime::compiler::llvm_jit::native_unwind_abi
{
    // Strong references deliberately require the matching paired provider.
    // Registration failure must be observable before publishing JIT addresses.
    extern "C" bool __uwvm_unw_add_fde_v1(void const* owner, void const* fde) noexcept;
    extern "C" void __uwvm_unw_retire_fdes_v1(void const* owner) noexcept;
}
# endif
#endif
