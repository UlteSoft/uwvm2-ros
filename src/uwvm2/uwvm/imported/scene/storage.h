/** @file
 * @brief New scene configuration storage, independent of all older host policies.
 */
#pragma once
#ifndef UWVM_MODULE
#include <uwvm2/imported/ros/scene/deployment.h>
#include <uwvm2/imported/wasi/wasip1/simulation_clock.h>
#elif !defined(UWVM_SCENE_CONFIGURATION_OWNER)
#error "Import uwvm2.uwvm.imported.scene.storage instead of including its storage header in a named module."
#endif
namespace uwvm2::uwvm::imported::scene
{
    namespace clock_transport=::uwvm2::imported::wasi::wasip1::simulation_clock;
    inline ::uwvm2::imported::ros::scene::deployment configuration{
        ::uwvm2::imported::ros::scene::simulation_source{clock_transport::enabled,clock_transport::read,clock_transport::wait,clock_transport::interrupt,
            clock_transport::system_origin}};
}
