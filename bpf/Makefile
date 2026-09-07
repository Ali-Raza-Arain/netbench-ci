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

.PHONY: all clean

all: $(OBJECTS)

$(BUILD)/%.bpf.o: %.bpf.c xdp_parse.h | $(BUILD)
	$(CLANG) $(CFLAGS) -c $< -o $@

$(BUILD):
	mkdir -p $(BUILD)

clean:
	rm -rf $(BUILD)
