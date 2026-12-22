/* Linux x86_64 paired-provider test. Run with --wrap=malloc, assertions enabled.
 * All unwind records describe data in this process. No generated code runs. */
#include <assert.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#ifdef NDEBUG
#error "This test requires assertions"
#endif

extern bool __uwvm_unw_add_fde_v1(const void *, const void *);
extern void __uwvm_unw_retire_fdes_v1(const void *);
extern void __unw_iterate_dwarf_unwind_cache(void (*)(uintptr_t, uintptr_t, uintptr_t, uintptr_t));
extern void __register_frame(const void *);
extern void __deregister_frame(const void *);
extern void *__real_malloc(size_t);

static _Thread_local bool refuse;
static _Thread_local int rejected;
void *__wrap_malloc(size_t n) {
    if (refuse) {
        ++rejected;
        return NULL;
    }
    return __real_malloc(n);
}

enum { writers = 4, records = 4096, per_writer = records / writers };
static unsigned char owners[writers];
/* CIE and PC-relative FDE produced by clang for int leaf(int x) {return x+1;}.
 * A zero PC displacement gives every copy its own distinct 4-byte range. */
static const unsigned char leaf[48] = {
    20,0,0,0, 0,0,0,0, 1,'z','R',0, 1,120,16,1, 27,12,7,8, 144,1,0,0,
    20,0,0,0, 28,0,0,0, 0,0,0,0, 4,0,0,0
};
static _Alignas(8) unsigned char frames[records][sizeof(leaf)];
static size_t counts[writers];
static size_t live;
static void count(uintptr_t begin, uintptr_t end, uintptr_t fde, uintptr_t group) {
    if (fde < (uintptr_t)frames || fde >= (uintptr_t)(frames + records)) return;
    assert(begin == fde + 8 && end == begin + 4);
    ++live;
    if (group >= (uintptr_t)owners && group < (uintptr_t)(owners + writers))
        counts[group - (uintptr_t)owners]++;
}
static void check(size_t expected) {
    live = 0;
    memset(counts, 0, sizeof(counts));
    __unw_iterate_dwarf_unwind_cache(count);
    assert(live == expected);
}
static void *publish(void *owner) {
    const size_t first = ((unsigned char *)owner - owners) * per_writer;
    for (size_t i = first; i < first + per_writer; ++i)
        assert(__uwvm_unw_add_fde_v1(owner, frames[i] + 24));
    return NULL;
}
static uint64_t ns(void) {
    struct timespec t;
    assert(clock_gettime(CLOCK_THREAD_CPUTIME_ID, &t) == 0);
    return (uint64_t)t.tv_sec * 1000000000 + (uint64_t)t.tv_nsec;
}
static uint64_t cycle(bool grouped) {
    uint64_t start = ns();
    if (grouped) {
        for (size_t i = 0; i < records; ++i)
            assert(__uwvm_unw_add_fde_v1(owners, frames[i] + 24));
        __uwvm_unw_retire_fdes_v1(owners);
    } else {
        for (size_t i = 0; i < records; ++i) __register_frame(frames[i] + 24);
        for (size_t i = 0; i < records; ++i) __deregister_frame(frames[i] + 24);
    }
    uint64_t elapsed = ns() - start;
    check(0);
    return elapsed;
}
int main(void) {
    for (size_t i = 0; i < records; ++i) memcpy(frames[i], leaf, sizeof(leaf));
    for (int i = 0; i < 64; ++i) assert(__uwvm_unw_add_fde_v1(owners, frames[i] + 24));
    refuse = true;
    assert(!__uwvm_unw_add_fde_v1(owners, frames[64] + 24));
    refuse = false;
    assert(rejected == 1);
    check(64);
    assert(__uwvm_unw_add_fde_v1(owners + 1, frames[64] + 24));
    __uwvm_unw_retire_fdes_v1(owners);
    check(1);
    assert(counts[1] == 1);
    __uwvm_unw_retire_fdes_v1(owners + 1);
    check(0);
    for (int round = 0; round < 20; ++round) {
        pthread_t threads[writers];
        for (int i = 0; i < writers; ++i)
            assert(pthread_create(&threads[i], NULL, publish, &owners[i]) == 0);
        for (int i = 0; i < writers; ++i) assert(pthread_join(threads[i], NULL) == 0);
        check(records);
        for (int i = 0; i < writers; ++i) {
            assert(counts[i] == per_writer);
            __uwvm_unw_retire_fdes_v1(&owners[i]);
            __uwvm_unw_retire_fdes_v1(&owners[i]);
            check(records - (i + 1) * per_writer);
        }
    }
    puts("per_fde_cpu_ns,grouped_cpu_ns");
    for (int i = 0; i < 15; ++i) {
        uint64_t a = cycle(i % 2), b = cycle(!(i % 2));
        printf("%llu,%llu\n", (unsigned long long)(i%2 ? b : a), (unsigned long long)(i%2 ? a : b));
    }
}
