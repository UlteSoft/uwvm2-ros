package main

import robot "github.com/UlteSoft/uwvm2-ros-sdk-v2/abb/robot"
import ros "github.com/UlteSoft/uwvm2-ros-sdk-v2/ros"

func main() {
	if _, st := (ros.ClockDomain{}).Read(1, 1, nil, nil); st != 22 {
		panic("primary pointer guard")
	}
	if robot.RawEncode(1, 1, 64, 12, 1024, 1024, 4096) != 0 {
		panic("encode")
	}
	if robot.RawDecode(1, 1, 1024, 12, 2048, 1024, 4096) != 0 {
		panic("decode")
	}
	if robot.RawEncode(1, 2, 64, 12, 1024, 1024, 4096) != 22 {
		panic("index")
	}
}
