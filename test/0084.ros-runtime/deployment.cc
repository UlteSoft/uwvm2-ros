/** @file
 * @brief Exercise deployment activation and runtime-generation retirement.
 * @details Initial runtime preparation retires an empty old epoch. It must
 * leave unactivated policy available while retirement of a used epoch must
 * permanently deny reuse, including a reused address with a new generation.
 */
#include <uwvm2/imported/ros/scene/deployment.h>
#include <cassert>
#include <barrier>
#include <thread>
using namespace uwvm2::imported::ros::scene;
void simulation_bindings()
{
    auto clock=[]()
    {
        grant result;
        result.alias="time";result.resource="time";result.kind=purpose::ros_clock;
        result.binding="simulation";result.actions={"clock.create","clock.read"};
        return result;
    };
    deployment unconfigured;
    assert(unconfigured.create("robot")==error::success);
    auto update=clock();update.actions.emplace("clock.update");
    assert(unconfigured.allow("robot",update)==error::unsupported);
    assert(unconfigured.allow("robot",clock())==error::success);
    assert(unconfigured.validate()==error::unsupported);
    simulation_source supplied{
        []() noexcept{return true;},
        [](std::uint64_t&) noexcept{assert(false);return false;},
        [](std::uint64_t,std::uint64_t&) noexcept{assert(false);return false;}};
    auto pin=clock();
    pin.alias="touch";pin.kind=purpose::guard;pin.resource="irq0";pin.actions={"guard.create","guard.take","resource.observe"};
    deployment missing{supplied};
    assert(missing.create("robot")==error::success);
    assert(missing.allow("robot",pin)==error::success);
    assert(missing.validate()==error::unsupported);
    auto interrupt=supplied;
    interrupt.interrupt=[](std::uint64_t,std::uint64_t,std::uint64_t&,std::uint64_t&)noexcept{assert(false);return false;};
    deployment pins{interrupt};
    assert(pins.create("robot")==error::success);
    for(auto bad:{"irq","irq-1","irq00","irq+1","irq64","guest","irq3x"})
    {
        auto x=pin;x.resource=bad;
        auto denied=pins.allow("robot",x);
        assert(!simulation_line(bad)&&(denied==error::unsupported||denied==error::invalid));
    }
    auto trigger=pin;trigger.actions.emplace("guard.trigger");
    assert(pins.allow("robot",trigger)==error::unsupported);
    assert(pins.allow("robot",pin)==error::success);
    auto duplicate=pin;duplicate.alias="copy";
    assert(pins.allow("robot",duplicate)==error::success);
    assert(pins.validate()==error::conflict);
    deployment mixed{supplied};
    assert(mixed.create("robot")==error::success);
    assert(mixed.allow("robot",clock())==error::success);
    auto local=clock();local.alias="host";local.binding="local";
    assert(mixed.allow("robot",local)==error::success);
    assert(mixed.validate()==error::conflict);
    deployment virtual_clock{supplied};
    assert(virtual_clock.create("robot")==error::success);
    assert(virtual_clock.allow("robot",clock())==error::success);
    assert(virtual_clock.validate()==error::success); // no transport I/O during validation
}

int main()
{
    simulation_bindings();
    deployment config;
    assert(config.create("robot")==error::success);
    assert(config.bind("robot","main")==error::success);
    assert(config.expose("robot","abi",exposure::allow)==error::success);
    config.retire_generation(1);
    assert(config.validate()==error::success);
    config.retire_generation(2); // Frozen policy still has no active runtime.
    int instance{};std::shared_ptr<broker> first,second;
    assert(config.select("main",{&instance,3},first)==error::success);
    config.retire_generation(2);
    assert(config.select("main",{&instance,3},second)==error::success&&first==second);
    assert(config.select("main",{&instance,4},second)==error::denied);
    config.retire_generation(3);
    assert(config.visible("main","abi")==exposure::hidden);
    assert(config.select("main",{&instance,3},second)==error::denied);
    assert(config.select("main",{&instance,4},second)==error::denied);
    deployment replacement;
    assert(replacement.create("robot")==error::success);
    assert(replacement.bind("robot","main")==error::success);
    assert(replacement.select("main",{&instance,9},first)==error::success);
    replacement.retire_member({&instance,9});
    assert(replacement.select("main",{&instance,9},second)==error::denied);
    assert(replacement.select("main",{&instance,10},second)==error::denied);

    deployment checked;
    assert(checked.create("robot")==error::success);
    assert(checked.bind("robot","main")==error::success);
    assert(checked.expose("robot","clock.read",exposure::deny)==error::success);
    assert(checked.expose("robot","guard.take",exposure::hidden)==error::success);
    auto sentinel=first;
    for(auto action:{"clock.read","guard.take","guard.trigger","clock.read.extra",""})
        assert(checked.select_exposed("main",action,{&instance,10},first)==error::denied&&first==sentinel);
    assert(checked.select_exposed("other","abi",{&instance,10},first)==error::denied&&first==sentinel);
    // Refused exposure must not freeze policy or bind the rejected epoch.
    assert(checked.expose("robot","abi",exposure::allow)==error::success);
    assert(checked.select_exposed("main","abi",{&instance,11},first)==error::success);
    assert(first!=sentinel);
    assert(checked.select_exposed("main","clock.read",{&instance,11},first)==error::denied);
    assert(checked.select_exposed("main","abi",{&instance,12},second)==error::denied);
    handle denied_cap{};
    assert(first->permissions.open({&instance,11},"ungranted",denied_cap)==error::denied);
    checked.retire_generation(10);
    assert(checked.select_exposed("main","abi",{&instance,11},second)==error::success&&first==second);
    checked.retire_member({&instance,11});
    assert(checked.select_exposed("main","abi",{&instance,11},second)==error::denied);
    checked.retire_generation(11);
    assert(checked.select_exposed("main","abi",{&instance,12},second)==error::denied);

    deployment adjacent;
    assert(adjacent.create("left")==error::success&&adjacent.create("right")==error::success);
    assert(adjacent.bind("left","left-module")==error::success);
    assert(adjacent.bind("right","right-module")==error::success);
    assert(adjacent.bind("right","left-module")==error::conflict);
    constexpr auto read=callable_index("clock.read");
    assert(adjacent.expose("left","clock.read",exposure::deny)==error::success);
    assert(adjacent.expose("right","clock.read",exposure::allow)==error::success);
    assert(adjacent.expose("left","clock.read",exposure::allow)==error::conflict);
    assert(adjacent.select_exposed("right-module",callable_names.size(),{&instance,13},first)==error::denied);
    assert(adjacent.select_exposed("right-module",read,{&instance,13},first)==error::success);
    assert(adjacent.select_exposed("left-module",read,{&instance,13},second)==error::denied);
    assert(adjacent.select_exposed("right-module",read,{&instance,14},second)==error::denied);
    adjacent.retire_member({&instance,13});
    assert(adjacent.select_exposed("right-module",read,{&instance,13},second)==error::denied);

    // Concurrent first calls cannot enroll two runtime epochs in one deployment.
    deployment concurrent;
    assert(concurrent.create("robot")==error::success);
    assert(concurrent.bind("robot","main")==error::success);
    assert(concurrent.expose("robot","abi",exposure::allow)==error::success);
    std::barrier start{3};
    std::array<error,2> results{};
    std::array<std::shared_ptr<broker>,2> selected{};
    auto enter=[&](std::size_t index)
    {start.arrive_and_wait();results[index]=concurrent.select_exposed("main","abi",{&instance,20+index},selected[index]);};
    std::thread left{enter,0u},right{enter,1u};start.arrive_and_wait();left.join();right.join();
    assert((results[0]==error::success)!=(results[1]==error::success));
    auto winner=results[0]==error::success?0u:1u;
    assert(results[1u-winner]==error::denied&&!selected[1u-winner]);
    concurrent.retire_generation(20+winner);
    assert(concurrent.select_exposed("main","abi",{&instance,20+winner},first)==error::denied);
}
