#include <uwvm2/imported/ros/scene/platform_agibot_driver.h>
#include <array>
#include <cassert>
#include <cstdint>
#include <string_view>

namespace scene = uwvm2::imported::ros::scene;
namespace routes = scene::agibot;
namespace profiles = scene::platform_extensions;
namespace spot = scene::boston_dynamics;

constexpr std::uint32_t type_id(std::string_view name)
{
    std::uint32_t id = 2166136261u;
    for(unsigned char c : name) id = (id ^ c) * 16777619u;
    return id;
}

void check_spot()
{
    constexpr auto old = profiles::find_boston_dynamics_profile("spot-sdk@5.0.1")->id;
    constexpr auto current = profiles::find_boston_dynamics_profile("spot-sdk@5.2.0")->id;
    constexpr auto orbit = profiles::find_boston_dynamics_profile("orbit-api@1.0.0")->id;
    static_assert(old == profiles::boston_dynamics_default && old != current);
    static_assert(profiles::find_boston_dynamics_profile("spot-sdk@9.0.0") == nullptr);

    // Field 12 of AprilTagProperties exists only in 5.2. Use the strict parser
    // so a forward-compatible unknown field can't mask a wrong table selection.
    constexpr auto tag = type_id("bosdyn.api.AprilTagProperties");
    constexpr std::uint8_t sample[]{0x60, 3};
    assert(spot::valid_frame(current, tag, 0, false, sample, true));
    assert(!spot::valid_frame(old, tag, 0, false, sample, true));
    assert(!spot::valid_frame(orbit, tag, 0, false, sample, false));
    constexpr auto fan = type_id("bosdyn.api.GetFanInformationResponse");
    assert(spot::valid_frame(current, fan, 0, true, {}, false));
    assert(!spot::valid_frame(old, fan, 0, true, {}, false));
    constexpr auto robot = type_id("wros.orbit.v1.Robot");
    constexpr std::uint8_t good[]{10, 2, 0xc3, 0xa9}, malformed[]{10, 2, 0xc0, 0x80};
    assert(spot::valid_frame(orbit, robot, 0, true, good, false));
    assert(!spot::valid_frame(orbit, robot, 0, true, malformed, false));
    assert(!spot::valid_frame(current, robot, 0, true, good, false));

    unsigned upgraded{}, reads{};
    for(auto const& route : routes::boston_dynamics_endpoints)
    {
        assert(routes::find_endpoint(route.digest) == &route);
        assert(routes::permits(&route, routes::path::boston_dynamics_feedback) == (route.role == 0));
        assert(routes::permits(&route, routes::path::boston_dynamics_command) == (route.role != 0));
        assert(!routes::permits(&route, routes::path::ros2_feedback));
        if(route.version == current) ++upgraded;
        if(route.version == orbit)
        {
            ++reads;
            assert(route.role == 2 && !route.motion && !route.method);
        }
        if(route.method > 0)
        {
            constexpr std::uint8_t next[]{3}, write[]{2}, bad[]{5, 1}, item[]{1};
            assert(spot::valid_frame(route.version, route.request, route.method, false, next, false));
            assert(spot::valid_frame(route.version, route.request, route.method, false, write, false) == bool(route.method & 1));
            assert(!spot::valid_frame(route.version, route.request, route.method, false, bad, false));
            assert(spot::valid_frame(route.version, route.response, route.method, true, item, false));
        }
    }
    assert(upgraded == 264 && reads == 3);
}

void check_industrial()
{
    constexpr auto melfa = profiles::find_ros2_profile("melfa-ros2@1.0.0")->id;
    constexpr auto khi = profiles::find_ros2_profile("khi-ros2@1.0.0")->id;
    static_assert(profiles::ros2_default == profiles::find_ros2_profile("jazzy@2.0.0")->id);
    static_assert(std::size(routes::industrial_endpoints) == 11);
    for(auto const& route : routes::industrial_endpoints)
    {
        assert(routes::find_endpoint(route.digest) == &route);
        assert(!route.request && route.response && !route.motion);
        assert(routes::permits(&route, routes::path::ros2_feedback));
        assert(!routes::permits(&route, routes::path::ros2_command));
        assert(!routes::permits(&route, routes::path::boston_dynamics_feedback));
        assert(routes::valid_payload(route, false, {}));
        constexpr std::uint8_t unexpected[]{0};
        assert(!routes::valid_payload(route, false, unexpected));
        assert(!routes::valid_payload(route, true, unexpected));
        for(auto profile : {profiles::ros2_default, route.version == melfa ? khi : melfa})
        {
            std::size_t required{};
            assert(scene::remaining_platforms::convert(profiles::platform_id::ros2, profile, route.response,
                routes::direction::decode, false, {}, {}, required) == routes::unsupported);
        }
    }

    // CDR1 sequence with one 0.5f sample, and a truncated length-prefixed frame.
    constexpr std::uint8_t packed[]{1,0,0,0,0,0,0,63};
    constexpr std::uint8_t le[]{0,1,0,0,1,0,0,0,0,0,0,63};
    constexpr std::uint8_t be[]{0,0,0,0,0,0,0,1,63,0,0,0};
    constexpr auto current = type_id("khi_msgs/msg/ActualCurrent");
    for(bool big : {true, false})
    {
        std::array<std::uint8_t, 12> out{};
        std::size_t n{};
        auto wire = big ? std::span{be} : std::span{le};
        auto convert = [&](auto dir, bool order, std::span<std::uint8_t const> src)
        {
            return scene::remaining_platforms::convert(profiles::platform_id::ros2, khi, current, dir, order, src, out, n);
        };
        assert(convert(routes::direction::encode, big, packed) == routes::ok);
        assert(n == wire.size() && std::equal(wire.begin(), wire.end(), out.begin()));
        assert(convert(routes::direction::decode, false, wire) == routes::ok);
        assert(n == sizeof(packed) && std::equal(std::begin(packed), std::end(packed), out.begin()));
        assert(convert(routes::direction::decode, false, wire.first(11)) == routes::invalid);
    }
}

int main()
{
    check_spot();
    check_industrial();
}
