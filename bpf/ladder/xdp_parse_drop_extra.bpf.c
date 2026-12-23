// SPDX-License-Identifier: (GPL-2.0-only OR BSD-2-Clause)
/*
 * xdp_parse_drop plus EXTRA_STEPS multiplications: a series of builds, each a little slower than
 * the one before, to find the smallest slowdown NetBench reports (BENCHMARK_METHODOLOGY § 10).
 * Built by "make -C bpf ladder" into bpf/build-ladder/, which is not part of the wheel.
 *
 * As in xdp_parse_drop_slow.bpf.c, the function name is that of the program it slows down.
 */
#include "../xdp_parse.h"

#ifndef EXTRA_STEPS
#error "set -DEXTRA_STEPS=N"
#endif

/*
 * Carried from packet to packet, so the steps form one chain. Without it the CPU works on the
 * steps of several packets at once. Even so, a chain shorter than the rest of the work for a packet
 * runs beside that work and costs nothing: judge a build by its measured cost, not by its steps.
 */
static volatile __u32 state = 1;

/* Each step needs the result of the one before. The asm keeps clang from folding the steps. */
static __always_inline void extra_steps(void)
{
	__u32 value = state;
	int i;

	for (i = 0; i < EXTRA_STEPS; i++) {
		value *= 2654435761U;
		asm volatile("" : "+r"(value));
	}
	state = value;
}

SEC("xdp")
int xdp_parse_drop(struct xdp_md *ctx)
{
	void *data = (void *)(long)ctx->data;
	void *data_end = (void *)(long)ctx->data_end;

	extra_steps();
	return parse_drop_action(data, data_end);
}

char LICENSE[] SEC("license") = "Dual BSD/GPL";
