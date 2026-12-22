#!/usr/bin/env bash
# Use only previously materialised, pinned model inputs. No renderer or robot connection.
set -euo pipefail
export MODELS="${MODELS:-$V/.tmp/field-observation-1216/startup-fix/models}"
export DEPLOYER="${DEPLOYER:-$V/../wros-deployer}"
export TEST="$SDK/platform/robot_state/tests" PYTHONPATH="$SDK/platform:$RUNNERS:$PYTHONPATH"
export UNITREE_ROOT="$MODELS/unitree_mujoco"
python3 -B -c 'from evidence import guard;guard()'
mkdir simulation
cd simulation
python3 -B "$TEST/../registry.py" --runtime "$V" --deployer "$DEPLOYER" --check
python3 -B -m unittest discover -s "$TEST" -p 'test_*.py' -v >unittest.log 2>&1 || { tail -20 unittest.log;exit 1; }
tail -4 unittest.log
llapi="$MODELS/roadrunner/sim/digit_sim/digit_ar_sim/llapi"
mkdir digit
for name in digit digit_full;do
    clang-19 -O2 -I"$llapi" "$TEST/$name.c" -o "digit/$name"
    "digit/$name" >"digit/$name.packet"
    opt=--digit-packet
    if [[ "$name" == digit_full ]];then opt=--digit-full-packet;fi
    python3 -B "$TEST/samples.py" --output "$PWD/digit" --digit-header "$llapi/lowlevelapi.h" "$opt" "$PWD/digit/$name.packet"
done
cpu=$(python3 -B -c 'import os;print(6 if 6 in os.sched_getaffinity(0) else min(os.sched_getaffinity(0)))')
printf '%s\n' "$cpu" >cpu
main=("$MODELS" --steps 1000 --generic-humanoid-xml "$MODELS/humanoid.xml")
vendor=("$UNITREE_ROOT" --unitree --steps 1000)
python3 -B "$TEST/trajectory.py" "${vendor[@]}" >unitree.jsonl
python3 -B "$TEST/trajectory.py" "${main[@]}" >trajectories.jsonl
taskset -c "$cpu" python3 -B "$TEST/measure_trajectory.py" "${vendor[@]}" --rounds 4 >unitree-bench.jsonl
taskset -c "$cpu" python3 -B "$TEST/measure_trajectory.py" "${main[@]}" --rounds 4 >bench-sim.jsonl
cd ..
python3 -B "$RUNNERS/motion_speed.py"
python3 -B "$RUNNERS/paired_state.py"
