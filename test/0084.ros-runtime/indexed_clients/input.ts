import {rawEncode, rawDecode} from "./uwrosv2/robot";
export function _start(): void {
    if (rawEncode(1, 1, 64, 12, 1024, 1024, 4096) != 0) unreachable();
    if (rawDecode(1, 1, 1024, 12, 2048, 1024, 4096) != 0) unreachable();
    if (rawEncode(1, 2, 64, 12, 1024, 1024, 4096) != 22) unreachable();
}
