/** Single, reviewed state stream. The driver never loads a simulator or a vendor library. */
#include "agibot_provider.h"

namespace
{
    namespace state_routes = uwvm2::imported::ros::scene::agibot;
    constexpr auto& names = state_routes::state_names;
    constexpr auto& contracts = state_routes::state_endpoints;
    constexpr std::string_view magic{"WRSPEER1"};
    static_assert(std::size(names) == std::size(contracts));
    static_assert(std::is_sorted(std::begin(names), std::end(names)));
    static_assert([] {
        for(auto const& route : contracts)
            if(route.role != 0 || route.motion || route.request || !route.response) return false;
        return true;
    }());
}
#include "platform_ros_driver.h"
