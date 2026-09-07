// SPDX-License-Identifier: (GPL-2.0-only OR BSD-2-Clause)
/* Parse Ethernet, IPv4 or IPv6, and UDP. Drop UDP to port 9; pass everything else. */
#include "xdp_parse.h"

SEC("xdp")
int xdp_parse_drop(struct xdp_md *ctx)
{
	void *data = (void *)(long)ctx->data;
	void *data_end = (void *)(long)ctx->data_end;

	return parse_drop_action(data, data_end);
}

char LICENSE[] SEC("license") = "Dual BSD/GPL";
