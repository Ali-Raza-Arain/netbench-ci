// SPDX-License-Identifier: Apache-2.0
/* Test harness: runs the parsing logic of bpf/xdp_parse.h as ordinary host code, without root. */
#include "xdp_parse.h"

int parse_drop(void *data, void *data_end)
{
	return parse_drop_action(data, data_end);
}

int parse_drop_slow(void *data, void *data_end)
{
	volatile __u32 sink = slow_checksum(data, data_end);

	(void)sink;
	return parse_drop_action(data, data_end);
}
