#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

// Send only the scalar import ABI. All memory accesses take place in the VM.
uint32_t transfer(uint64_t key, uint32_t mem, uint64_t req, uint64_t n, uint64_t dst, uint64_t cap,
                  uint64_t written) {
    printf("abb.wire.encode %" PRIu64 " %" PRIu32 " %" PRIu64 " %" PRIu64 " %" PRIu64 " %" PRIu64
           " %" PRIu64 "\n",
           key, mem, req, n, dst, cap, written);
    fflush(stdout);
    uint32_t code;
    if (scanf("%" SCNu32, &code) != 1)
        abort();
    return code;
}
extern __typeof(transfer) u2ros_abb_encode __attribute__((alias("transfer")));
extern __typeof(transfer) _raw_abb_wire_encode __attribute__((alias("transfer")));
extern __typeof(transfer) uwrosv2_d_plat_abb_encode __attribute__((alias("transfer")));
extern __typeof(transfer) uwrosv2_nim_plat_abb_wire_encode __attribute__((alias("transfer")));
#ifdef JVM
#include <jni.h>
JNIEXPORT jint JNICALL Java_u2rosv2_platform_abb_Robot_rawEncode(JNIEnv *env, jclass cls, jlong key,
                                                                 jint mem, jlong req, jlong n, jlong dst,
                                                                 jlong cap, jlong written) {
    return transfer(key, mem, req, n, dst, cap, written);
}
#endif
#ifdef CALL_PROBE
extern int probe(void);
int main(void) { return probe(); }
#endif
// Unused methods in Objective-C metadata stay live in the linked image.
// Fail immediately if a client reaches any import outside this probe.
#ifdef OBJC_CLIENT
uint32_t u2ros_abb_version(void) { abort(); }
uint32_t u2ros_abb_profile(void) { abort(); }
#define UNUSED(name)                                                                                       \
    uint32_t name(uint64_t a, uint32_t b, uint64_t c, uint64_t d, uint64_t e, uint64_t f, uint64_t g) {    \
        abort();                                                                                           \
    }
UNUSED(u2ros_abb_command_submit)
UNUSED(u2ros_abb_feedback_submit)
UNUSED(u2ros_abb_decode)
#endif
