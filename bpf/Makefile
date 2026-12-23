# SPDX-License-Identifier: (GPL-2.0-only OR BSD-2-Clause)
# Build the sample XDP programs. Needs clang and libbpf-dev (LAB_SETUP § 2). Compiling loads nothing.
CLANG ?= clang
BUILD := build
ARCH := $(shell uname -m)

# -fdebug-compilation-dir=. keeps the build path, which can hold a user name, out of the objects.
CFLAGS := -O2 -g -target bpf -Wall -Werror -fdebug-compilation-dir=. \
	-I/usr/include/$(ARCH)-linux-gnu

SOURCES := $(wildcard *.bpf.c)
OBJECTS := $(patsubst %.bpf.c,$(BUILD)/%.bpf.o,$(SOURCES))

# The slowdown series (ladder/), one object per number of extra steps. Not in $(BUILD): all of it ships in the wheel.
LADDER_BUILD := build-ladder
LADDER_STEPS := 2 4 8 10 12 14 16 20 32 64 128 256
LADDER := $(LADDER_STEPS:%=$(LADDER_BUILD)/xdp_parse_drop_extra%.bpf.o)

.PHONY: all ladder clean

all: $(OBJECTS)

$(BUILD)/%.bpf.o: %.bpf.c xdp_parse.h | $(BUILD)
	$(CLANG) $(CFLAGS) -c $< -o $@

ladder: $(LADDER)

$(LADDER_BUILD)/xdp_parse_drop_extra%.bpf.o: ladder/xdp_parse_drop_extra.bpf.c xdp_parse.h | $(LADDER_BUILD)
	$(CLANG) $(CFLAGS) -funroll-loops -DEXTRA_STEPS=$* -c $< -o $@

$(BUILD) $(LADDER_BUILD):
	mkdir -p $@

clean:
	rm -rf $(BUILD) $(LADDER_BUILD)
