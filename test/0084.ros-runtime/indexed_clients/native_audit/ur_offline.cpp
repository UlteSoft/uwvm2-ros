// Offline RTDE test double. The audited method bodies are included from a
// pinned source distribution. Only construction and the transport are replaced.
#include <cassert>
#include <cmath>
#include <iostream>
#include <sstream>
#include <ur_rtde/rtde_control_interface.h>
#include <ur_rtde/rtde_io_interface.h>
#include <ur_rtde/rtde_receive_interface.h>
#include <ur_rtde/robot_state.h>

urcl::comm::TCPServer::~TCPServer() = default;
namespace ur_rtde {
#include "bodies.inc"

using Command = RTDE::RobotCommand;
using Type = Command::Type;
using Values = std::vector<double>;
Values sample{0.11, -0.22, 0.33, -0.44, 0.55, 0.66};
RTDEControlInterface::RTDEControlInterface(std::string, double, uint16_t, int, int) {}
RTDEControlInterface::~RTDEControlInterface() = default;
RTDEIOInterface::RTDEIOInterface(std::string, bool, bool, int) {}
RTDEIOInterface::~RTDEIOInterface() = default;
RTDEReceiveInterface::RTDEReceiveInterface(std::string, double, std::vector<std::string> variables, bool, bool, int)
    : robot_state_(std::make_shared<RobotState>(variables)) {
    if (!variables.empty()) {
        int32_t mode = 7, safety = 2;
        assert(robot_state_->setStateData("actual_q", sample));
        assert(robot_state_->setStateData("robot_mode", mode));
        assert(robot_state_->setStateData("safety_mode", safety));
    }
}
RTDEReceiveInterface::~RTDEReceiveInterface() = default;

struct Expected {
    Type type;
    int recipe;
    Values values;
    int async = -1;
} expected{};
bool reply;
unsigned calls, mask, bits;

bool RTDEControlInterface::sendCommand(const Command &cmd) {
    ++calls;
    assert(cmd.type_ == expected.type && cmd.recipe_id_ == expected.recipe);
    assert(cmd.val_ == expected.values);
    if (expected.async >= 0) assert(cmd.async_ == expected.async);
    return reply;
}
bool RTDEIOInterface::sendCommand(const Command &cmd) {
    ++calls;
    assert(cmd.type_ == Type::SET_STD_DIGITAL_OUT && cmd.recipe_id_ == 2);
    assert(cmd.std_digital_out_mask_ == mask && cmd.std_digital_out_ == bits);
    return reply;
}
template<class Error, class F>
void rejects(F fn) {
    unsigned before = calls;
    try { fn(); } catch (const Error &) { assert(calls == before); return; }
    throw std::logic_error("expected rejection");
}
template<class F>
void sends(Expected want, F fn) {
    expected = want;
    unsigned before = calls;
    assert(fn() == reply && calls == before + 1);
}
} // namespace ur_rtde

int main() {
    using namespace ur_rtde;
    RTDEControlInterface c("");
    RTDEIOInterface io("");
    const auto motion = [](std::initializer_list<double> tail) {
        auto result = sample;
        result.insert(result.end(), tail);
        return result;
    };
    for (bool result : {false, true}) {
        reply = result;
        for (bool async : {false, true}) {
            sends({Type::MOVEJ, 1, motion({0.2, 0.3}), async}, [&]{ return c.moveJ(sample,0.2,0.3,async); });
            sends({Type::MOVEL, 1, motion({0.3, 0.2}), async}, [&]{ return c.moveL(sample,0.3,0.2,async); });
            sends({Type::STOPJ, 19, {1.3}, async}, [&]{ c.stopJ(1.3,async); return reply; });
        }
        sends({Type::SERVOJ, 2, motion({0.1,0.2,0.003,0.08,300})},
              [&]{ return c.servoJ(sample,0.1,0.2,0.003,0.08,300); });
        sends({Type::SPEEDJ, 13, motion({0.2,0.007})}, [&]{ return c.speedJ(sample,0.2,0.007); });
        sends({Type::SET_PAYLOAD, 7, {1.4,0,0,0}}, [&]{ return c.setPayload(1.4); });
        sends({Type::SET_PAYLOAD, 7, {1.4,0.2,0.3,0.4}}, [&]{ return c.setPayload(1.4,{0.2,0.3,0.4}); });
        sends({Type::ZERO_FT_SENSOR, 4, {}}, [&]{ return c.zeroFtSensor(); });
        for (unsigned id = 0; id < 8; ++id) for (bool level : {false,true}) {
            mask = 1u << id;
            bits = level ? mask : 0;
            sends({}, [&]{ return io.setStandardDigitalOut(id,level); });
        }
    }
    rejects<std::range_error>([&]{ c.moveJ(sample,-1,0.2); });
    rejects<std::invalid_argument>([&]{ c.moveJ(sample,0.2,NAN); });
    rejects<std::range_error>([&]{ c.moveL(sample,0.2,-1); });
    rejects<std::invalid_argument>([&]{ c.moveL(sample,NAN,0.2); });
    rejects<std::range_error>([&]{ c.servoJ(sample,0.2,0.3,0.003,0.01,300); });
    rejects<std::range_error>([&]{ c.servoJ(sample,0.2,0.3,0.003,0.08,10); });
    rejects<std::range_error>([&]{ c.speedJ(sample,-1,0.02); });
    assert(calls == 54);
    RTDEReceiveInterface r("",-1,{"actual_q","robot_mode","safety_mode"}), empty("");
    assert(r.getActualQ() == sample && r.getRobotMode() == 7 && r.getSafetyMode() == 2);
    rejects<std::runtime_error>([&]{ empty.getActualQ(); });
    rejects<std::runtime_error>([&]{ empty.getRobotMode(); });
    rejects<std::runtime_error>([&]{ empty.getSafetyMode(); });
    std::cout << "RTDE 54 sends 7 invalid 3 reads 3 missing\n";
}
