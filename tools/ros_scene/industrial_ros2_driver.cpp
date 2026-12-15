/** Read-only Mitsubishi MELFA and Kawasaki KHI ROS 2 attachments. */
#include "agibot_provider.h"
namespace {
namespace contracts_source = uwvm2::imported::ros::scene::agibot;
constexpr auto& names = contracts_source::industrial_names;
constexpr auto& contracts = contracts_source::industrial_endpoints;
constexpr std::string_view magic{"INDROS2", 8};
static_assert(std::size(names) == std::size(contracts));
static_assert(std::is_sorted(std::begin(names), std::end(names)));
}
#include "platform_ros_driver.h"
