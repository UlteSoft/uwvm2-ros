// Included inside uwvm2::runtime::lib with the preload and replay helpers in scope.
namespace
{
    // Resolve only in the immediate caller's index space. The call lease pins
    // the module, never the linear byte range. Recheck that range at every copy.
    // Threaded execution, replay and external providers retain their callbacks.
    [[nodiscard]] inline native_memory_t const* native_ros_record_memory(::std::size_t index) noexcept
    {
#if defined(UWVM_IMPORT_ROSV2)
# if UWVM2_HAS_THREADED_PROFILE_HOST_API
        if(threaded_profile::has_active_host_call()) [[unlikely]] return nullptr;
# endif
# if defined(UWVM_RUNTIME_LLVM_JIT) && defined(UWVM_UTILS_HAS_FAST_IO_NATIVE_THREAD)
        if(checkpoint_replay_selected.load(::std::memory_order_acquire) || g_runtime.checkpoint_profile) [[unlikely]] return nullptr;
# endif
        auto const& context{get_preload_call_context()};
        if(!context.trusted_ros_call || context.capi_function || context.module_id >= g_runtime.modules.size()) [[unlikely]] return nullptr;
        auto const* module{g_runtime.modules.index_unchecked(context.module_id).runtime_module};
        if(!module || !requested_preload_memory_rights(context.preload_module_memory_attribute,index).allow_access) [[unlikely]] return nullptr;
        auto const imports{module->imported_memory_vec_storage.size()};
        if(index < imports)
        {
            resolved_preload_memory_t resolved{};
            if(!resolve_preload_memory(*module,index,resolved)) [[unlikely]] return nullptr;
            return resolved.native_memory;
        }
        auto const local_index{index - imports};
        if(local_index >= module->local_defined_memory_vec_storage.size()) [[unlikely]] return nullptr;
        return ::std::addressof(module->local_defined_memory_vec_storage.index_unchecked(local_index).memory);
#else
        (void)index;
#endif
        return nullptr;
    }

    [[nodiscard]] inline constexpr bool ros_record_overlap(::std::uint64_t a, ::std::size_t an,
                                                           ::std::uint64_t b, ::std::size_t bn) noexcept
    {
        return a <= b ? static_cast<bool>((bn != 0u) & (b - a < an))
                      : static_cast<bool>((an != 0u) & (a - b < bn));
    }

    [[nodiscard]] inline constexpr bool disjoint_ros_record(rosv2_memory_span input, rosv2_memory_span output,
                                                            ::std::uint64_t length, bool disjoint_io) noexcept
    {
        bool const io_ok{!disjoint_io || !ros_record_overlap(input.offset,input.size,output.offset,output.size)};
        return static_cast<bool>(
            static_cast<unsigned>(!ros_record_overlap(input.offset,input.size,length,8u)) &
            static_cast<unsigned>(!ros_record_overlap(output.offset,output.size,length,8u)) &
            io_ok);
    }

    template<bool Write, typename Buffer>
    [[nodiscard]] inline bool copy_ros_record_bytes(::std::byte* begin, ::std::size_t extent,
        ::std::uint64_t offset, Buffer* buffer, ::std::size_t size) noexcept
    {
        ::std::size_t checked{};
        if(!validate_preload_copy_range(extent,offset,size,checked)) [[unlikely]] return false;
        if(!size) return true;
        if(!begin || !buffer) [[unlikely]] return false;
        if constexpr(Write) ::std::memcpy(begin + checked,buffer,size);
        else ::std::memcpy(buffer,begin + checked,size);
        return true;
    }

    inline void read_ros_bytes(void* destination, ::std::byte* source, ::std::size_t size, bool shared) noexcept
    {
        if(shared)
        {
            ::uwvm2::runtime::memtag::copy_shared_bytes<false>(source,destination,size);
        }
        else ::std::memcpy(destination,source,size);
    }

    template<bool Shared>
    inline void write_ros_bytes(::std::byte* destination, void const* source, ::std::size_t size) noexcept
    {
        if constexpr(Shared)
        {
            ::uwvm2::runtime::memtag::copy_shared_bytes<true>(destination,const_cast<void*>(source),size);
        }
        else ::std::memcpy(destination,source,size);
    }

    [[nodiscard]] inline constexpr ::std::array<::std::byte,8u> encode_ros_u64_le(::std::uint64_t value) noexcept
    {
        return {
            static_cast<::std::byte>(value),
            static_cast<::std::byte>(value >> 8u),
            static_cast<::std::byte>(value >> 16u),
            static_cast<::std::byte>(value >> 24u),
            static_cast<::std::byte>(value >> 32u),
            static_cast<::std::byte>(value >> 40u),
            static_cast<::std::byte>(value >> 48u),
            static_cast<::std::byte>(value >> 56u)};
    }

    template<bool Shared>
    inline void write_ros_u64_le(::std::byte* destination, ::std::uint64_t value) noexcept
    {
        if constexpr(Shared)
        {
            ::std::atomic_ref<::std::byte>{destination[0]}.store(static_cast<::std::byte>(value),::std::memory_order_relaxed);
            ::std::atomic_ref<::std::byte>{destination[1]}.store(static_cast<::std::byte>(value >> 8u),::std::memory_order_relaxed);
            ::std::atomic_ref<::std::byte>{destination[2]}.store(static_cast<::std::byte>(value >> 16u),::std::memory_order_relaxed);
            ::std::atomic_ref<::std::byte>{destination[3]}.store(static_cast<::std::byte>(value >> 24u),::std::memory_order_relaxed);
            ::std::atomic_ref<::std::byte>{destination[4]}.store(static_cast<::std::byte>(value >> 32u),::std::memory_order_relaxed);
            ::std::atomic_ref<::std::byte>{destination[5]}.store(static_cast<::std::byte>(value >> 40u),::std::memory_order_relaxed);
            ::std::atomic_ref<::std::byte>{destination[6]}.store(static_cast<::std::byte>(value >> 48u),::std::memory_order_relaxed);
            ::std::atomic_ref<::std::byte>{destination[7]}.store(static_cast<::std::byte>(value >> 56u),::std::memory_order_relaxed);
        }
        else
        {
#if defined(__BYTE_ORDER__) && defined(__ORDER_LITTLE_ENDIAN__) && (__BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__)
            ::std::memcpy(destination,::std::addressof(value),sizeof(value));
#else
            auto const count{encode_ros_u64_le(value)};
            ::std::memcpy(destination,count.data(),count.size());
#endif
        }
    }

    inline bool ros_checks_tags(::std::size_t index) noexcept
    {
        auto const* const caller{get_active_preload_runtime_module()};
        return !caller || caller->memory_checks_tags(index);
    }

    [[gnu::noinline]] void record_unmasked_ros_fault(::std::size_t index, ::std::uint64_t raw,
                                                     ::uwvm2::extension::memtag::access_result result) noexcept
    {
        ::uwvm2::extension::memtag::scoped_access_checks const checks{ros_checks_tags(index)};
        ::uwvm2::runtime::memtag::record_host_fault(index,raw,result);
    }

    template<bool Write>
    [[gnu::noinline]] bool checked_ros_copy(native_memory_t const& owner, ::std::size_t index, ::std::uint64_t raw,
                                            void* buffer, ::std::size_t size) noexcept
    {
        namespace mt = ::uwvm2::runtime::memtag;
        namespace emt = ::uwvm2::extension::memtag;
        if(owner.memtag_shadow.ignored_bits())
        {
            emt::scoped_access_checks const checks{ros_checks_tags(index)};
            if(size && !buffer) [[unlikely]]
            {
                mt::record_host_fault(index,raw,{.error=emt::access_error::out_of_bounds});
                return false;
            }
            auto const checked{mt::copy_masked_host_access<Write>(owner,raw,buffer,size)};
            if(!checked) [[unlikely]]
            {
                mt::record_host_fault(index,raw,checked);
                return false;
            }
            return true;
        }
        if(size && !buffer) [[unlikely]]
        {
            record_unmasked_ros_fault(index,raw,{.error=emt::access_error::out_of_bounds});
            return false;
        }
        auto const checked{mt::copy_unmasked_host_access<Write>(owner,raw,buffer,size)};
        if(!checked) [[unlikely]]
        {
            record_unmasked_ros_fault(index,raw,checked);
            return false;
        }
        return true;
    }

    // Take one length snapshot and (if necessary) one shared tag lease for
    // all three proofs and the request copy. Never hold either over dispatch.
    // Replies are independently rechecked at the point of publication.
    template<bool Copy, typename Address, bool Shared>
    inline bool prepare_masked_record(native_memory_t const& owner, ::std::size_t index, rosv2_memory_span request,
        rosv2_memory_span output, ::std::uint64_t length, bool disjoint_io, void* destination) noexcept
    {
        namespace mt = ::uwvm2::runtime::memtag;
        if(!mt::details::configured<Address,Shared>(owner)) [[unlikely]] return false;
        return mt::details::with_snapshot(owner,[&](::std::span<::std::byte> data) noexcept
        {
            return owner.memtag_shadow.template with_shared_tag_lease<Shared>([&]() noexcept
            {
                auto const owner_index{owner.diagnostic_owner_memory_index};
                auto const view{owner.memtag_shadow.template view<Address,Shared>(data.size())};
                auto prove = [&](::std::uint64_t raw, ::std::size_t size) noexcept -> ::uwvm2::extension::memtag::access_result
                {
                    if constexpr(!::std::is_same_v<Address,::std::uint64_t>)
                    {
                        if(raw > (::std::numeric_limits<Address>::max)()) [[unlikely]]
                            return {.error=::uwvm2::extension::memtag::access_error::out_of_bounds,.address=raw};
                    }
                    return mt::details::check_view<false>(view,static_cast<Address>(raw),0u,size,owner_index);
                };
                auto const input{prove(request.offset,request.size)};
                if(!input) [[unlikely]] { mt::record_host_fault(index,request.offset,input); return false; }
                auto const reply{prove(output.offset,output.size)};
                if(!reply) [[unlikely]] { mt::record_host_fault(index,output.offset,reply); return false; }
                auto const word{prove(length,8u)};
                if(!word) [[unlikely]] { mt::record_host_fault(index,length,word); return false; }
                request.offset=input.address;
                output.offset=reply.address;
                if(!disjoint_ros_record(request,output,word.address,disjoint_io)) [[unlikely]] return false;
                if constexpr(Copy)
                {
                    if(!request.size) return true;
                    auto* const source{mt::native_pointer_unlocked(owner,input)};
                    if constexpr(Shared) mt::copy_shared_bytes<false>(source,destination,request.size);
                    else ::std::memcpy(destination,source,request.size);
                }
                return true;
            });
        });
    }

    template<bool Copy>
    inline bool prepare_unmasked_checked_record(native_memory_t const& owner, ::std::size_t index,
        rosv2_memory_span request, rosv2_memory_span output, ::std::uint64_t length, void* destination) noexcept
    {
        namespace mt = ::uwvm2::runtime::memtag;
        namespace emt = ::uwvm2::extension::memtag;
        return mt::details::with_snapshot(owner,[&](::std::span<::std::byte> data) noexcept
        {
            auto const extent{data.size()};
            auto const check = [&](::std::uint64_t raw, ::std::size_t size) noexcept
            {
                if(raw > extent || size > extent - raw) [[unlikely]]
                {
                    record_unmasked_ros_fault(index,raw,{.error=emt::access_error::out_of_bounds,.address=raw});
                    return false;
                }
                return true;
            };
            if(!check(request.offset,request.size) || !check(output.offset,output.size) || !check(length,8u))
                return false;
            if constexpr(Copy)
            {
                if(request.size)
                    read_ros_bytes(destination,data.data() + static_cast<::std::size_t>(request.offset),
                                   request.size,owner.memtag_shadow.shared());
            }
            return true;
        });
    }

    template<typename Address, bool Shared>
    inline bool write_masked_result(native_memory_t const& owner, ::std::size_t index, ::std::uint64_t length,
                                    ::std::uint64_t output, void const* source, ::std::size_t size) noexcept
    {
        namespace mt = ::uwvm2::runtime::memtag;
        namespace emt = ::uwvm2::extension::memtag;
        if(!mt::details::configured<Address,Shared>(owner)) [[unlikely]]
        {
            auto count{encode_ros_u64_le(static_cast<::std::uint64_t>(size))};
            return checked_ros_copy<true>(owner,index,length,count.data(),count.size());
        }
        return mt::details::with_snapshot(owner,[&](::std::span<::std::byte> data) noexcept
        {
            return owner.memtag_shadow.template with_shared_tag_lease<Shared>([&]() noexcept
            {
                auto const owner_index{owner.diagnostic_owner_memory_index};
                auto const view{owner.memtag_shadow.template view<Address,Shared>(data.size())};
                auto prove = [&](::std::uint64_t raw, ::std::size_t bytes) noexcept -> emt::access_result
                {
                    if constexpr(!::std::is_same_v<Address,::std::uint64_t>)
                    {
                        if(raw > (::std::numeric_limits<Address>::max)()) [[unlikely]]
                            return {.error=emt::access_error::out_of_bounds,.address=raw};
                    }
                    return mt::details::check_view<false>(view,static_cast<Address>(raw),0u,bytes,owner_index);
                };
                auto const word{prove(length,8u)};
                if(!word) [[unlikely]] { mt::record_host_fault(index,length,word); return false; }
                write_ros_u64_le<Shared>(mt::native_pointer_unlocked(owner,word),static_cast<::std::uint64_t>(size));
                if(!size) return true;
                if(!source) [[unlikely]]
                {
                    mt::record_host_fault(index,output,{.error=emt::access_error::out_of_bounds});
                    return false;
                }
                auto const reply{prove(output,size)};
                if(!reply) [[unlikely]] { mt::record_host_fault(index,output,reply); return false; }
                write_ros_bytes<Shared>(mt::native_pointer_unlocked(owner,reply),source,size);
                return true;
            });
        });
    }

    inline bool write_unmasked_checked_result(native_memory_t const& owner, ::std::size_t index,
        ::std::uint64_t length, ::std::uint64_t output, void const* source, ::std::size_t size) noexcept
    {
        namespace mt = ::uwvm2::runtime::memtag;
        namespace emt = ::uwvm2::extension::memtag;
        constexpr auto max_size{static_cast<::std::uint64_t>((::std::numeric_limits<::std::size_t>::max)())};
        if(length > max_size || 8u > max_size - length) [[unlikely]]
        {
            record_unmasked_ros_fault(index,length,{.error=emt::access_error::out_of_bounds,.address=length});
            return false;
        }
        auto const len_offset{static_cast<::std::size_t>(length)};
        auto const len_end{len_offset + 8u};
        return mt::details::with_snapshot(owner,[&](::std::span<::std::byte> data) noexcept
        {
            auto const extent{data.size()};
            if(len_end > extent) [[unlikely]]
            {
                record_unmasked_ros_fault(index,length,{.error=emt::access_error::out_of_bounds,.address=length});
                return false;
            }
            bool const shared{owner.memtag_shadow.shared()};
            auto* const base{data.data()};
            if(shared) write_ros_u64_le<true>(base + len_offset,static_cast<::std::uint64_t>(size));
            else write_ros_u64_le<false>(base + len_offset,static_cast<::std::uint64_t>(size));
            if(!size) return true;
            if(!source) [[unlikely]]
            {
                record_unmasked_ros_fault(index,output,{.error=emt::access_error::out_of_bounds});
                return false;
            }
            if(output > extent || size > extent - output) [[unlikely]]
            {
                record_unmasked_ros_fault(index,output,{.error=emt::access_error::out_of_bounds,.address=output});
                return false;
            }
            auto const out_offset{static_cast<::std::size_t>(output)};
            if(shared) write_ros_bytes<true>(base + out_offset,source,size);
            else write_ros_bytes<false>(base + out_offset,source,size);
            return true;
        });
    }

    [[gnu::noinline]] bool write_checked_ros_result(native_memory_t const& owner, ::std::size_t index,
        ::std::uint64_t length, ::std::uint64_t output, void const* source, ::std::size_t size) noexcept
    {
        if(owner.memtag_shadow.ignored_bits())
        {
            ::uwvm2::extension::memtag::scoped_access_checks const checks{ros_checks_tags(index)};
            auto const dispatch = [&]<typename Address>() noexcept
            {
                if(owner.memtag_shadow.shared())
                    return write_masked_result<Address,true>(owner,index,length,output,source,size);
                return write_masked_result<Address,false>(owner,index,length,output,source,size);
            };
            using width = ::uwvm2::extension::memtag::address_width;
            auto const shadow_width{owner.memtag_shadow.width()};
            if(shadow_width==width::i32) return dispatch.template operator()<::std::uint32_t>();
            if(shadow_width==width::i64) return dispatch.template operator()<::std::uint64_t>();
            ::uwvm2::runtime::memtag::record_host_fault(index,length,
                {.error=::uwvm2::extension::memtag::access_error::memory_not_representable});
            return false;
        }
        return write_unmasked_checked_result(owner,index,length,output,source,size);
    }

    [[gnu::noinline]] bool fallback_write_ros_result(::std::size_t index, ::std::uint64_t length,
        ::std::uint64_t output, void const* source, ::std::size_t size) noexcept
    {
        auto const count{encode_ros_u64_le(static_cast<::std::uint64_t>(size))};
        return preload_memory_write_host_api(index,length,count.data(),count.size()) &&
               (!size || preload_memory_write_host_api(index,output,source,size));
    }

    struct ros_record_options
    {
        void* destination{};
        bool disjoint_io{};
    };

    template<bool Copy>
    [[gnu::noinline]] bool prepare_checked_ros_record(native_memory_t const& owner, ::std::size_t index,
        rosv2_memory_span request, rosv2_memory_span output, ::std::uint64_t length,
        ros_record_options options) noexcept
    {
        auto const [destination,disjoint_io]{options};
        if(owner.memtag_shadow.ignored_bits())
        {
            ::uwvm2::extension::memtag::scoped_access_checks const checks{ros_checks_tags(index)};
            auto const dispatch = [&]<typename Address>() noexcept
            {
                if(owner.memtag_shadow.shared())
                    return prepare_masked_record<Copy,Address,true>(owner,index,request,output,length,disjoint_io,destination);
                return prepare_masked_record<Copy,Address,false>(owner,index,request,output,length,disjoint_io,destination);
            };
            using width = ::uwvm2::extension::memtag::address_width;
            auto const shadow_width{owner.memtag_shadow.width()};
            if(shadow_width==width::i32) return dispatch.template operator()<::std::uint32_t>();
            if(shadow_width==width::i64) return dispatch.template operator()<::std::uint64_t>();
            return false;
        }
        if(!disjoint_ros_record(request,output,length,disjoint_io)) [[unlikely]] return false;
        return prepare_unmasked_checked_record<Copy>(owner,index,request,output,length,destination);
    }

    template<bool Copy>
    [[gnu::noinline]] bool fallback_ros_record(::std::size_t index, rosv2_memory_span request,
        rosv2_memory_span output, ::std::uint64_t length, ros_record_options options) noexcept
    {
        auto const [destination,disjoint_io]{options};
        // A concurrent grow can make the scalar validation succeed. Preserve
        // the original guest address (including any tag) for the checked read.
        auto const original{request.offset};
        return preload_memory_normalize_range_host_api(index,request.offset,request.size,request.offset) &&
               preload_memory_normalize_range_host_api(index,output.offset,output.size,output.offset) &&
               preload_memory_normalize_range_host_api(index,length,8u,length) &&
               disjoint_ros_record(request,output,length,disjoint_io) &&
               (!Copy || !request.size || preload_memory_read_host_api(index,original,destination,request.size));
    }

    template<bool Copy>
    [[nodiscard]] [[gnu::always_inline]] inline bool prepare_ros_record(::std::size_t index,
        rosv2_memory_span request, rosv2_memory_span output, ::std::uint64_t length,
        ros_record_options options) noexcept
    {
        auto const [destination,disjoint_io]{options};
        if constexpr(Copy)
        {
            if(!destination && request.size) [[unlikely]] return false;
        }
        if(auto const* native{native_ros_record_memory(index)}) [[likely]]
        {
            if(requires_checked_preload_copy(*native)) [[unlikely]]
                return prepare_checked_ros_record<Copy>(*native,index,request,output,length,options);
            if(!disjoint_ros_record(request,output,length,disjoint_io)) [[unlikely]] return false;
            bool handled{};
            bool const ok{with_native_preload_copy_access(*native,[&](::std::byte* begin,::std::size_t extent) noexcept
            {
                if(!begin && extent) [[unlikely]] return false;
                handled = true;
                ::std::size_t start{}, checked{};
                if(!validate_preload_copy_range(extent,request.offset,request.size,start) ||
                   !validate_preload_copy_range(extent,output.offset,output.size,checked) ||
                   !validate_preload_copy_range(extent,length,8u,checked)) [[unlikely]] return false;
                if constexpr(Copy)
                {
                    if(request.size) ::std::memcpy(destination,begin + start,request.size);
                }
                return true;
            })};
            if(handled) [[likely]] return ok;
        }
        return fallback_ros_record<Copy>(index,request,output,length,options);
    }
}

extern "C++" bool rosv2_validate_record_host_api(::std::size_t index, rosv2_memory_span request,
    rosv2_memory_span output, ::std::uint64_t length, bool disjoint_io) noexcept
{
    return prepare_ros_record<false>(index,request,output,length,{.disjoint_io=disjoint_io});
}

extern "C++" bool rosv2_read_record_host_api(::std::size_t index, rosv2_memory_span request,
    rosv2_memory_span output, ::std::uint64_t length, void* destination) noexcept
{
    return prepare_ros_record<true>(index,request,output,length,{.destination=destination});
}

extern "C++" bool rosv2_read_disjoint_record_host_api(::std::size_t index, rosv2_memory_span request,
    rosv2_memory_span output, ::std::uint64_t length, void* destination) noexcept
{
    return prepare_ros_record<true>(index,request,output,length,{.destination=destination,.disjoint_io=true});
}

extern "C++" bool rosv2_memory_read_host_api(::std::size_t index, ::std::uint64_t offset, void* destination, ::std::size_t size) noexcept
{
    if(auto const* native{native_ros_record_memory(index)}) [[likely]]
    {
        if(requires_checked_preload_copy(*native)) [[unlikely]]
            return checked_ros_copy<false>(*native,index,offset,destination,size);
        return with_native_preload_copy_access(*native,[&](::std::byte* begin,::std::size_t extent) noexcept
        { return copy_ros_record_bytes<false>(begin,extent,offset,destination,size); });
    }
    return preload_memory_read_host_api(index,offset,destination,size);
}

extern "C++" bool rosv2_memory_write_host_api(::std::size_t index, ::std::uint64_t offset, void const* source, ::std::size_t size) noexcept
{
    if(auto const* native{native_ros_record_memory(index)}) [[likely]]
    {
        if(requires_checked_preload_copy(*native)) [[unlikely]]
            return checked_ros_copy<true>(*native,index,offset,const_cast<void*>(source),size);
        return with_native_preload_copy_access(*native,[&](::std::byte* begin,::std::size_t extent) noexcept
        { return copy_ros_record_bytes<true>(begin,extent,offset,source,size); });
    }
    return preload_memory_write_host_api(index,offset,source,size);
}

extern "C++" bool rosv2_memory_write_result_host_api(::std::size_t index, ::std::uint64_t length,
    ::std::uint64_t output, void const* source, ::std::size_t size) noexcept
{
    if(auto const* native{native_ros_record_memory(index)}) [[likely]]
    {
        if(requires_checked_preload_copy(*native)) [[unlikely]]
            return write_checked_ros_result(*native,index,length,output,source,size);
        return with_native_preload_copy_access(*native,[&](::std::byte* begin,::std::size_t extent) noexcept
        {
            ::std::size_t checked_length{};
            if(!validate_preload_copy_range(extent,length,8u,checked_length) || !begin) [[unlikely]] return false;
            write_ros_u64_le<false>(begin + checked_length,static_cast<::std::uint64_t>(size));
            if(!size) return true;
            ::std::size_t checked_output{};
            if(!validate_preload_copy_range(extent,output,size,checked_output) || !source) [[unlikely]] return false;
            ::std::memcpy(begin + checked_output,source,size);
            return true;
        });
    }
    return fallback_write_ros_result(index,length,output,source,size);
}
