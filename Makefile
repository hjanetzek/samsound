CC = gcc
CFLAGS = -shared -fPIC -O2 -std=c99 -Wall

INTERP_LIB = samsound/core/libsam8905_interp.so

.PHONY: all clean

all: $(INTERP_LIB)

$(INTERP_LIB): samsound/core/interp_c.c
	$(CC) $(CFLAGS) -o $@ $< -lm

clean:
	rm -f $(INTERP_LIB)
