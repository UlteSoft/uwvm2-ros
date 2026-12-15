#include <uwvm2/imported/ros/scene/platform_agibot_driver.h>
#include <array>
#include <cassert>
#include <cstring>
#include <span>
#include <string_view>

namespace scene = uwvm2::imported::ros::scene;
namespace state = scene::robot_state;
namespace profiles = scene::platform_extensions;
namespace routes = scene::agibot;

// Independent scalar decoder. Decode a complete Unicode scalar in each field
// so that a truncated frame or name cannot borrow bytes from its neighbour.
static bool reference_text(state::view text)
{
    while(!text.empty())
    {
        unsigned code = text.front();
        text = text.subspan(1);
        if(code == 0) return false;
        if(code < 128) continue;
        if(code < 0xc2 || code > 0xf4) return false;
        auto const extra = code < 0xe0 ? 1u : code < 0xf0 ? 2u : 3u;
        if(text.size() < extra) return false;
        code &= 63u >> extra;
        for(auto const b : text.first(extra))
        {
            if(b < 128 || b >= 192) return false;
            code = (code << 6) | (b & 63);
        }
        if((extra == 2 && code < 0x800) || (extra == 3 && code < 0x10000) ||
           (code >= 0xd800 && code <= 0xdfff) || code > 0x10ffff) return false;
        text = text.subspan(extra);
    }
    return true;
}

static bool reference_record(state::view bytes)
{
    if(bytes.size() < 24 || std::memcmp(bytes.data(), "WRJ1", 4) || state::u32(bytes, 12) >= 1000000000u) return false;
    auto const count = state::u16(bytes, 16), flags = state::u16(bytes, 18), frame = state::u16(bytes, 20);
    if(count > 128 || flags > 7 || (!count && flags) || frame > 255 || state::u16(bytes, 22)) return false;
    bytes = bytes.subspan(24);
    if(bytes.size() < frame || !reference_text(bytes.first(frame))) return false;
    bytes = bytes.subspan(frame);
    for(unsigned i{}; i < count; ++i)
    {
        if(bytes.empty()) return false;
        auto const n = bytes.front();
        bytes = bytes.subspan(1);
        if(n == 0 || n > 95 || bytes.size() < n || !reference_text(bytes.first(n))) return false;
        bytes = bytes.subspan(n);
    }
    for(unsigned channel{1}; channel <= 4; channel <<= 1)
        if(flags & channel)
            for(unsigned i{}; i < count; ++i)
            {
                if(bytes.size() < 8 || (state::u16(bytes, 6) & 0x7ff0u) == 0x7ff0u) return false;
                bytes = bytes.subspan(8);
            }
    return bytes.empty();
}

static void check_record_boundaries()
{
    std::array<std::uint8_t, 24 + 255 + 128 * (96 + 24) + 2> storage{};
    auto bytes = std::span{storage}.subspan(1);
    for(unsigned frame : {0u, 7u, 31u, 32u, 33u, 255u})
        for(unsigned count : {0u, 1u, 3u, 128u})
            for(unsigned flags{}; flags < 8; ++flags)
            {
                std::memset(bytes.data(), 0, bytes.size());
                std::memcpy(bytes.data(), "WRJ1", 4);
                bytes[16] = static_cast<std::uint8_t>(count);
                bytes[18] = static_cast<std::uint8_t>(flags);
                bytes[20] = static_cast<std::uint8_t>(frame);
                std::memset(bytes.data() + 24, 'f', frame);
                std::size_t end = 24 + frame;
                for(unsigned j{}; j < count; ++j)
                {
                    unsigned const n = count == 128 ? 95u : j == 0 ? 31u : j == 1 ? 1u : 32u;
                    bytes[end++] = static_cast<std::uint8_t>(n);
                    std::memset(bytes.data() + end, 'j', n);
                    end += n;
                }
                auto const text_end = end;
                for(unsigned bit{1}; bit <= 4; bit <<= 1)
                    if(flags & bit) end += 8 * count;
                auto const sample = bytes.first(end);
                assert(state::valid_ros(sample) == (count > 0 || !flags));
                assert(!state::valid_ros(bytes.first(end - 1)));
                assert(!state::valid_ros(bytes.first(end + 1)));
                if(end != text_end)
                {
                    bytes[end - 2] = 0xf0;
                    bytes[end - 1] = 0x7f;
                    assert(!state::valid_ros(sample));
                    bytes[end - 2] = bytes[end - 1] = 0;
                }
                if(count == 128) continue;
                for(std::size_t i{}; i < end; ++i)
                {
                    assert(!state::valid_ros(sample.first(i)));
                    auto const old = sample[i];
                    for(unsigned value : {0u, 1u, 95u, 96u, 127u, 128u, 191u, 194u, 224u, 237u, 240u, 244u, 255u})
                    {
                        sample[i] = static_cast<std::uint8_t>(value);
                        assert(state::valid_ros(sample) == reference_record(sample));
                    }
                    sample[i] = old;
                }
                for(std::size_t i{24}; i + 4 <= text_end; ++i)
                {
                    std::uint8_t old[4];
                    std::memcpy(old, sample.data() + i, 4);
                    std::memcpy(sample.data() + i, "\xf0\x9f\xa4\x96", 4);
                    assert(state::valid_ros(sample) == reference_record(sample));
                    std::memcpy(sample.data() + i, old, 4);
                }
            }
}

int main()
{
    check_record_boundaries();
    static_assert(std::size(profiles::state_profiles) == std::size(routes::state_endpoints));
    std::array<std::uint8_t, state::max_bytes + 1> bytes{}, output{};
    // Unaligned names, embedded zero, malformed UTF-8 and cross-word scalars.
    for(unsigned n = 1; n <= 255; ++n)
    {
        auto name = std::span{bytes}.subspan(1, n);
        std::memset(name.data(), 'x', n);
        assert(state::valid_text(name));
        for(unsigned i{}; i < n; ++i)
        {
            for(auto c : {0, 0x80, 0xc0, 0xff})
            {
                name[i] = static_cast<std::uint8_t>(c);
                assert(!state::valid_text(name));
            }
            if(n - i >= 4)
            {
                std::memcpy(name.data() + i, "\xf4\x8f\xbf\xbf", 4);
                assert(state::valid_text(name));
                name[i + 1] = 0x90;
                assert(!state::valid_text(name));
                std::memset(name.data() + i, 'x', 4);
            }
            name[i] = 'x';
        }
    }
    std::size_t required{};
    for(auto const& p : profiles::state_profiles)
    {
        std::uint32_t id{};
        assert(profiles::find_robot_state_profile_id(p.name, id) && id == p.id);
        auto call = [&](std::size_t n, bool big = false, bool rmw = false, std::size_t limit = state::max_bytes)
        {
            return state::convert(id, p.type, big, rmw, std::span{bytes}.first(n),
                                  std::span{output}.first(limit), required);
        };
        if(p.type != state::joint_state_id)
        {
            bool const ros = p.type == state::ros_joint_state_id;
            assert(ros || p.type == state::digit_observation_id);
            for(unsigned flags{}; flags < (ros ? 8u : 2u); ++flags)
            {
                bytes.fill(0);
                std::memcpy(bytes.data(), ros ? "WRJ1" : "WDO1", 4);
                for(unsigned i{}; i != 4; ++i) bytes[4 + i] = static_cast<std::uint8_t>(id >> (8 * i));
                std::size_t n = 872;
                if(ros)
                {
                    bytes[11] = 0x80; // signed seconds
                    bytes[16] = 1;
                    bytes[18] = static_cast<std::uint8_t>(flags);
                    bytes[20] = 2;
                    bytes[24] = 0xc2;
                    bytes[25] = 0xa3;
                    bytes[26] = 1;
                    bytes[27] = 'x';
                    n = 28 + 8 * ((flags & 1) + ((flags >> 1) & 1) + (flags >> 2));
                }
                else
                {
                    bytes[8] = static_cast<std::uint8_t>(flags);
                    bytes[10] = 100;
                }
                assert(call(n) == routes::ok && required == n && !std::memcmp(bytes.data(), output.data(), n));
                assert(call(n, false, false, n - 1) == routes::too_large && required == n);
                assert(call(n, true) == routes::invalid && call(n, false, true) == routes::invalid);
                for(std::size_t i{}; i < n; ++i) assert(call(i) == routes::invalid && !required);
                assert(call(n + 1) == routes::invalid);
                auto reject = [&](unsigned i, std::uint8_t value)
                {
                    auto old = bytes[i];
                    bytes[i] = value;
                    assert(call(n) == routes::invalid && !required);
                    bytes[i] = old;
                };
                if(ros)
                {
                    reject(15, 60); reject(16, 129); reject(18, 8); reject(22, 1);
                    reject(24, 0xc0); reject(25, 'a'); reject(26, 0); reject(27, 0);
                }
                else
                {
                    reject(8, 2); reject(10, 101); reject(12, 1); reject(23, 128);
                }
                for(std::size_t i = ros ? 28 : 16; i < n; i += 8)
                {
                    bytes[i + 6] = 0xf8;
                    reject(static_cast<unsigned>(i + 7), 0x7f);
                    bytes[i + 6] = 0;
                }
                assert(state::convert(id, state::joint_state_id, false, false, bytes, output, required) == routes::unsupported);
            }
            continue;
        }
        for(unsigned flags{}; flags != 4; ++flags)
        {
            bytes.fill(0);
            std::memcpy(bytes.data(), "WRS1", 4);
            for(unsigned i{}; i != 4; ++i) bytes[4 + i] = static_cast<std::uint8_t>(id >> (8 * i));
            bytes[18] = static_cast<std::uint8_t>(flags);
            auto names = p.joints.empty() ? std::string_view{"a,b"} : p.joints;
            std::size_t n = 20;
            while(!names.empty())
            {
                auto name = names.substr(0, names.find(','));
                ++bytes[16];
                bytes[n++] = static_cast<std::uint8_t>(name.size());
                std::memcpy(bytes.data() + n, name.data(), name.size());
                n += name.size() + 8u * (1 + (flags & 1) + (flags >> 1));
                names.remove_prefix(name.size());
                if(!names.empty()) names.remove_prefix(1);
            }
            assert(call(n) == routes::ok && required == n && !std::memcmp(bytes.data(), output.data(), n));
            assert(call(n, false, false, n - 1) == routes::too_large && required == n);
            assert(call(n, true) == routes::invalid && call(n, false, true) == routes::invalid);
            for(std::size_t i{}; i < n; ++i) assert(call(i) == routes::invalid && !required);
            assert(call(n + 1) == routes::invalid);
            for(auto const pos : {0, 4, 17, 19, 20, 21})
            {
                bytes[pos] ^= 0x80;
                assert(call(n) == routes::invalid);
                bytes[pos] ^= 0x80;
            }
            bytes[n - 1] = 0x7f;
            bytes[n - 2] = 0xf0;
            assert(call(n) == routes::invalid);
            bytes[n - 2] = 0xf8;
            assert(call(n) == routes::invalid);
            bytes[n - 1] = bytes[n - 2] = 0;
            if(p.joints.empty()) bytes[21] = 'b';  // duplicated name
            else bytes[21] = bytes[21] == 'Z' ? 'Y' : 'Z';  // valid alphabet, wrong model
            assert(call(n) == routes::invalid);
        }
        assert(state::convert(id, 0, false, false, bytes, output, required) == routes::unsupported);
    }
    assert(state::convert(0, state::joint_state_id, false, false, bytes, output, required) == routes::unsupported);
}
