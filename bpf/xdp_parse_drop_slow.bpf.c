// SPDX-License-Identifier: (GPL-2.0-only OR BSD-2-Clause)
/*
 * Same actions as xdp_parse_drop, plus deliberate extra work: the known-regression fixture that
 * proves "compare" detects a slower program.
 *
 * The function has the same name as in xdp_parse_drop.bpf.c on purpose. The program name is part
 * of what makes two results comparable, so this object is a slower build of that program, as a
 * pull request would make it: run it with "netbench ab ... --b build/xdp_parse_drop_slow.bpf.o".
 */
#include "xdp_parse.h"

SEC("xdp")
int xdp_parse_drop(struct xdp_md *ctx)
{
	void *data = (void *)(long)ctx->data;
	void *data_end = (void *)(long)ctx->data_end;
	/* volatile: otherwise the compiler deletes the work, because nothing uses the result. */
	volatile __u32 sink = slow_checksum(data, data_end);

	(void)sink;
	return parse_drop_action(data, data_end);
}

char LICENSE[] SEC("license") = "Dual BSD/GPL";
