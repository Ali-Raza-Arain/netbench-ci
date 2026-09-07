/* SPDX-License-Identifier: (GPL-2.0-only OR BSD-2-Clause) */
/*
 * Parsing shared by the parse-drop programs. It takes plain data and data_end pointers, so tests
 * can run the same code on the host without loading anything into the kernel.
 */
#ifndef NETBENCH_XDP_PARSE_H
#define NETBENCH_XDP_PARSE_H

#include <linux/bpf.h>
#include <linux/if_ether.h>
#include <linux/in.h>
#include <linux/ip.h>
#include <linux/ipv6.h>
#include <linux/udp.h>
#include <bpf/bpf_endian.h>
#include <bpf/bpf_helpers.h>

#define DROP_UDP_PORT 9
#define IP_FRAGMENT_OFFSET_MASK 0x1FFF
#define SLOW_ROUNDS 64

/*
 * The UDP destination port in host byte order, or -1 when the frame is not a complete UDP packet
 * we can see: truncated, not IPv4/IPv6, a later IPv4 fragment (no UDP header in it), or an IPv6
 * extension header (not walked).
 */
static __always_inline int udp_dst_port(void *data, void *data_end)
{
	struct ethhdr *eth = data;
	struct udphdr *udp;

	if ((void *)(eth + 1) > data_end)
		return -1;

	if (eth->h_proto == bpf_htons(ETH_P_IP)) {
		struct iphdr *ip = (void *)(eth + 1);

		if ((void *)(ip + 1) > data_end)
			return -1;
		if (ip->version != 4 || ip->ihl < 5 || ip->protocol != IPPROTO_UDP)
			return -1;
		if (ip->frag_off & bpf_htons(IP_FRAGMENT_OFFSET_MASK))
			return -1;
		udp = (void *)ip + ip->ihl * 4;
	} else if (eth->h_proto == bpf_htons(ETH_P_IPV6)) {
		struct ipv6hdr *ip6 = (void *)(eth + 1);

		if ((void *)(ip6 + 1) > data_end)
			return -1;
		if (ip6->nexthdr != IPPROTO_UDP)
			return -1;
		udp = (void *)(ip6 + 1);
	} else {
		return -1;
	}

	if ((void *)(udp + 1) > data_end)
		return -1;
	return bpf_ntohs(udp->dest);
}

/* Drop UDP to DROP_UDP_PORT; pass everything else. */
static __always_inline int parse_drop_action(void *data, void *data_end)
{
	return udp_dst_port(data, data_end) == DROP_UDP_PORT ? XDP_DROP : XDP_PASS;
}

/*
 * Deliberate, bounded extra work for the regression fixture: SLOW_ROUNDS rounds of a rotate-and-add
 * checksum over the first 8 bytes of the frame. It changes nothing the program returns. The verifier
 * walks every round with i known, so each read is a constant offset inside the 8 checked bytes. A
 * packet-dependent index would reset that check and need its own data_end comparison.
 */
static __always_inline __u32 slow_checksum(void *data, void *data_end)
{
	__u16 *words = data;
	__u32 sum = 0;
	int i;

	if ((void *)(words + 4) > data_end)
		return 0;
	for (i = 0; i < SLOW_ROUNDS; i++) {
		sum += words[i & 3];
		sum = (sum << 1) | (sum >> 31);
	}
	return sum;
}

#endif /* NETBENCH_XDP_PARSE_H */
