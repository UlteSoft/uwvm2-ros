// Unchecked private ADM bulk operations use the same stable owner and active
// byte length as scalar accesses. Keep the complete diagnostic bridge on the
// slow edge and for checked, shared, provider or debugger-managed accesses.

[[nodiscard]] inline bool can_emit_llvm_jit_private_bulk(runtime_local_func_llvm_jit_emit_state_t const& state) noexcept
{
    auto const& info{state.selected_memory_access_info};
    if(info.memory_p == nullptr || info.direct_memory_is_shared || info.stable_memory_begin == nullptr ||
       info.stable_memory_length_p == nullptr || info.stable_memory_reserved_span_bytes == 0uz ||
       state.emit_debug_safe_points || threaded_host_emission_scope::selected()) { return false; }

    namespace mt = ::uwvm2::extension::memtag;
    auto const& shadow{info.memory_p->memtag_shadow};
    return shadow.ignored_bits() != 0u && !shadow.shared() && !shadow.hardware_selected() &&
        (!shadow.enabled() || !state.execute_memtag) && !mt::asynchronous_requested() &&
        !mt::hardware_checked_access_requested();
}

inline void llvm_jit_private_bulk_move(::std::byte* destination, ::std::byte const* source, ::std::size_t bytes) noexcept
{
    if(bytes != 0uz) { ::std::memmove(destination, source, bytes); }
}

inline void llvm_jit_private_bulk_fill(::std::byte* destination, ::std::uint32_t value, ::std::size_t bytes) noexcept
{
    if(bytes != 0uz) { ::std::memset(destination, static_cast<unsigned char>(value), bytes); }
}

template<bool Copy>
[[nodiscard]] inline bool emit_llvm_jit_private_bulk(runtime_local_func_llvm_jit_emit_state_t& state,
    ::llvm::Value* destination, ::llvm::Value* source_or_fill, ::llvm::Value* length, ::llvm::function_ref<bool()> emit_slow) noexcept
{
    auto& b{*state.ir_builder};
    auto const& info{state.selected_memory_access_info};
    auto const module{state.local_func_storage_ptr->runtime_module_ptr};
    auto const name{::uwvm2::utils::container::u8concat_uwvm(get_llvm_runtime_module_symbol_prefix(*module), u8"_memory",
        state.current_memory_index, u8"_begin")};
    auto* const base{get_llvm_external_host_byte_span_pointer(b, reinterpret_cast<::std::uintptr_t>(info.stable_memory_begin),
        info.stable_memory_reserved_span_bytes, ::uwvm2::utils::container::u8string_view{name.data(), name.size()})};
    auto* const live_length{emit_llvm_jit_memory_length(state, true)};
    if(base == nullptr || live_length == nullptr) { return false; }

    auto* const mask{b.getInt64(info.memory_p->memtag_shadow.address_mask())};
    auto const offset{[&](::llvm::Value* operand) noexcept
    {
        return b.CreateAnd(b.CreateZExtOrTrunc(operand, b.getInt64Ty()), mask, "memory.bulk.offset");
    }};
    auto* const destination_offset{offset(destination)};
    ::llvm::Value* source_offset{};
    if constexpr(Copy) { source_offset = offset(source_or_fill); }
    auto* const bytes{b.CreateZExtOrTrunc(length, b.getInt64Ty())};
    auto* const limit{b.CreateZExtOrTrunc(live_length, b.getInt64Ty())};
    auto* const last_start{b.CreateSub(limit, bytes, "memory.bulk.last_start")};
    auto* outside{b.CreateOr(b.CreateICmpUGT(bytes, limit), b.CreateICmpUGT(destination_offset, last_start))};
    if constexpr(Copy) { outside = b.CreateOr(outside, b.CreateICmpUGT(source_offset, last_start)); }

    auto const constant{::llvm::dyn_cast<::llvm::ConstantInt>(length)};
    bool const empty{constant != nullptr && constant->isZero()};
    auto* const function{b.GetInsertBlock()->getParent()};
    auto* const slow{::llvm::BasicBlock::Create(b.getContext(), "memory.bulk.slow", function)};
    auto* const done{::llvm::BasicBlock::Create(b.getContext(), "memory.bulk.done", function)};
    auto* const access{empty ? done : ::llvm::BasicBlock::Create(b.getContext(), "memory.bulk.access", function)};
    b.CreateCondBr(outside, slow, access, ::llvm::MDBuilder{b.getContext()}.createBranchWeights(1u, 256u));
    b.SetInsertPoint(slow);
    // The slow edge retains the original raw operands, trap ordering and fault
    // diagnostics. Both ranges must pass before the first byte is written.
    if(!emit_slow()) { return false; }
    b.CreateBr(done);
    if(!empty)
    {
        b.SetInsertPoint(access);
        auto* const native{live_length->getType()};
        auto const pointer{[&](::llvm::Value* canonical) noexcept
        {
            return b.CreateGEP(b.getInt8Ty(), base, b.CreateZExtOrTrunc(canonical, native));
        }};
        auto* const target{pointer(destination_offset)};
        ::llvm::Value* input{source_or_fill};
        if constexpr(Copy) { input = pointer(source_offset); }

        constexpr unsigned max_inline_bytes{32u};
        if(constant != nullptr && constant->getZExtValue() <= max_inline_bytes)
        {
            auto const count{static_cast<unsigned>(constant->getZExtValue())};
            auto* const vector{::llvm::FixedVectorType::get(b.getInt8Ty(), count)};
            ::llvm::Value* value{};
            if constexpr(Copy)
            {
                // Fetch the entire span first, including when the two ranges
                // overlap. Keep the load on the proven side of the bounds check.
                auto* const load{b.CreateAlignedLoad(vector, input, ::llvm::Align{1u}, "memory.bulk.bytes")};
                load->setVolatile(true);
                value = load;
            }
            else { value = b.CreateVectorSplat(count, b.CreateTrunc(input, b.getInt8Ty())); }
            static_cast<void>(finalize_llvm_jit_direct_memory_store(b.CreateStore(value, target), ::llvm::Align{1u}));
        }
        else
        {
            constexpr auto transfer{[]() noexcept
            {
                if constexpr(Copy) { return &llvm_jit_private_bulk_move; }
                else { return &llvm_jit_private_bulk_fill; }
            }()};
            auto* const signature{::llvm::FunctionType::get(b.getVoidTy(), {b.getPtrTy(), input->getType(), native}, false)};
            auto* const helper{get_llvm_runtime_bridge_function_symbol_value<transfer>(b, signature)};
            if(helper == nullptr) { return false; }
            apply_llvm_jit_host_calling_conv(b.CreateCall(signature, helper,
                {target, input, b.CreateZExtOrTrunc(bytes, native)}));
        }
        b.CreateBr(done);
    }
    b.SetInsertPoint(done);
    return true;
}
