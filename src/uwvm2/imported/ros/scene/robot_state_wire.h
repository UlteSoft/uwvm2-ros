/** Read-only native telemetry. WRS1, WRJ1 and WDO1 have separate type and route contracts. */
#pragma once
#include "platform_module.h"
#include "platform_agibot_cdr.h"

namespace uwvm2::imported::ros::scene::robot_state
{
    inline constexpr unsigned joint_state_id = 203624100u;
    inline constexpr unsigned ros_joint_state_id = 2554271266u;
    inline constexpr unsigned digit_observation_id = 108819624u;
    inline constexpr std::size_t max_bytes = 20u + 128u * (1u + 95u + 24u);
    using view = std::span<std::uint8_t const>;

    inline unsigned u16(view data, std::size_t at) noexcept
    {
        return unsigned(data[at]) | (unsigned(data[at + 1]) << 8);
    }
    inline unsigned u32(view data, std::size_t at) noexcept
    {
        return u16(data, at) | (u16(data, at + 2) << 16);
    }
    inline bool finite_values(view data, std::size_t at) noexcept
    {
        // Only inspect the exponent. Never load an unaligned binary64 or evaluate a signalling NaN.
        for(; at < data.size(); at += 8)
            if((u16(data, at + 6) & 0x7ff0u) == 0x7ff0u) return false;
        return true;
    }

    inline bool valid_text(view data) noexcept
    {
        // Only touch the local copy. Check a full block before advancing.
        // A zero or high bit sends the remainder to the scalar UTF-8 decoder.
        auto const special = [](std::uint64_t word) noexcept
        {
            return (word | (word - 0x0101010101010101ULL)) & 0x8080808080808080ULL;
        };
        std::size_t i{};
        while(data.size() - i >= 32)
        {
            std::uint64_t block[4];
            std::memcpy(block, data.data() + i, sizeof block);
            if(special(block[0]) | special(block[1]) | special(block[2]) | special(block[3])) break;
            i += sizeof block;
        }
        while(i < data.size())
        {
            if(data.size() - i >= 8)
            {
                std::uint64_t word;
                std::memcpy(&word, data.data() + i, sizeof word);
                if(!special(word))
                {
                    i += sizeof word;
                    continue;
                }
            }
            auto const c = data[i++];
            if(c == 0) return false;
            if(c < 128) continue;
            unsigned const n = c >= 0xf0 ? 3 : c >= 0xe0 ? 2 : 1;
            if(c < 0xc2 || c > 0xf4 || data.size() - i < n) return false;
            auto const first = data[i];
            if((c == 0xe0 && first < 0xa0) || (c == 0xed && first >= 0xa0) ||
               (c == 0xf0 && first < 0x90) || (c == 0xf4 && first >= 0x90)) return false;
            for(unsigned j{}; j < n; ++j) if((data[i++] & 0xc0) != 0x80) return false;
        }
        return true;
    }

    inline bool valid_ros(view bytes) noexcept
    {
        if(bytes.size() < 24 || std::memcmp(bytes.data(), "WRJ1", 4) != 0 || u32(bytes, 12) >= 1000000000u) return false;
        auto const count = u16(bytes, 16), flags = u16(bytes, 18), frame = u16(bytes, 20);
        if(count > 128 || flags > 7 || frame > 255 || u16(bytes, 22)) return false;
        if(!count)
            return !flags && bytes.size() == 24u + frame && (!frame || valid_text(bytes.subspan(24)));
        unsigned const channels = (flags & 1u) + ((flags >> 1) & 1u) + (flags >> 2);
        auto const values = count * channels * 8u;
        if(bytes.size() - 24 < frame + values) return false;
        auto const end = bytes.size() - values;
        std::size_t pos = 24 + frame;
        for(unsigned i{}; i < count; ++i)
        {
            if(pos >= end) return false;
            auto const n = bytes[pos++];
            if(!n || n > 95) return false;
            pos += n; // At most 128 names of 95 bytes each.
        }
        // Each name length is now known to be nonzero ASCII. These bytes
        // cannot be UTF-8 continuations, so no sequence can cross a field
        // boundary. Validate frame, lengths and names in one bounded scan.
        return pos == end && valid_text(bytes.subspan(24, end - 24)) && finite_values(bytes, end);
    }

    inline bool valid_digit(view bytes) noexcept
    {
        // Header, original clock in seconds, base, IMU, 20 motors and 10 passive joints.
        return bytes.size() == 16 + 107 * 8 && std::memcmp(bytes.data(), "WDO1", 4) == 0 &&
               u16(bytes, 8) <= 1 && u16(bytes, 10) <= 100 && !u32(bytes, 12) &&
               !(bytes[23] & 0x80u) && finite_values(bytes, 16);
    }

    inline bool valid_joints(platform_extensions::state_entry const& entry, view bytes) noexcept
    {
        if(bytes.size() < 20 || std::memcmp(bytes.data(), "WRS1", 4) != 0) return false;
        unsigned const count = u16(bytes, 16), flags = u16(bytes, 18);
        if(!count || count > 128 || flags > 3) return false;
        unsigned const width = 8u * (1u + (flags & 1u) + (flags >> 1));
        auto expected = entry.joints;
        // The registered list is sorted, unique and alphabet-checked at generation time.
        // A length byte replaces each comma, plus one byte for the first entry.
        if(entry.count && (entry.count != count || bytes.size() != 21 + expected.size() + count * width)) return false;
        std::string_view previous;
        std::size_t pos = 20;
        for(unsigned i{}; i < count; ++i)
        {
            if(pos == bytes.size()) return false;
            auto const n = bytes[pos++];
            if(!n || n > 95 || n + width > bytes.size() - pos) return false;
            std::string_view const name{reinterpret_cast<char const*>(bytes.data() + pos), n};
            if(entry.count)
            {
                if(!expected.starts_with(name)) return false;
                expected.remove_prefix(n);
                if(i + 1 < count)
                {
                    if(!expected.starts_with(',')) return false;
                    expected.remove_prefix(1);
                }
            }
            else
            {
                if(name <= previous) return false;
                for(auto c : name)
                    if(!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') ||
                         c == '_' || c == '-' || c == '.' || c == '/')) return false;
                previous = name;
            }
            pos += n;
            if(!finite_values(bytes.subspan(pos, width), 0)) return false;
            pos += width;
        }
        return pos == bytes.size() && expected.empty();
    }

    inline agibot::status convert(unsigned profile, unsigned type, bool big, bool rmw,
                                 view bytes, std::span<std::uint8_t> output, std::size_t& required) noexcept
    {
        required = 0;
        auto const* entry = platform_extensions::state_profile(profile);
        if(!entry || type != entry->type) return agibot::unsupported;
        if(big || rmw || bytes.size() < 8 || bytes.size() > max_bytes || u32(bytes, 4) != profile)
            return agibot::invalid;
        bool const valid = type == joint_state_id ? valid_joints(*entry, bytes) :
                           type == ros_joint_state_id ? valid_ros(bytes) :
                           type == digit_observation_id && valid_digit(bytes);
        if(!valid) return agibot::invalid;
        required = bytes.size();
        if(output.size() < required) return agibot::too_large;
        if(output.data() != bytes.data()) std::memmove(output.data(), bytes.data(), required);
        return agibot::ok;
    }
}
