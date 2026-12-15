const ext = @import("robot.zig").ext;
const clock = @import("clock.zig");
const cap = @import("capability.zig");
export fn _start() void {
    var b: [16]u8 = undefined;
    if (clock.readRecord(1, 1, "x", &b).status != 22) @trap();
    if (cap.openSlice("test", 1).status != 22) @trap();
    if (ext.encode(1, 1, 64, 12, 1024, 1024, 4096) != 0) @trap();
    if (ext.decode(1, 1, 1024, 12, 2048, 1024, 4096) != 0) @trap();
    if (ext.encode(1, 2, 64, 12, 1024, 1024, 4096) != 22) @trap();
}
