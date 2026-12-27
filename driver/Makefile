# HELION EC Kernel Module Makefile (Fedora 45 / Linux 6.12..7.2+)

obj-m += helion_ec.o
ccflags-y += -Wall -Wextra -Wno-unused-parameter

KVER ?= $(shell uname -r)
KDIR ?= /lib/modules/$(KVER)/build
PWD  := $(shell pwd)

PKG_NAME := helion-ec
PKG_VER  := 1.0.0
DKMS_SRC := /usr/src/$(PKG_NAME)-$(PKG_VER)

.PHONY: all modules clean install uninstall sign dkms-install dkms-remove

all: modules

modules:
	$(MAKE) -C $(KDIR) M=$(PWD) modules

clean:
	$(MAKE) -C $(KDIR) M=$(PWD) clean

install: modules
	$(MAKE) -C $(KDIR) M=$(PWD) modules_install
	depmod -a $(KVER)

uninstall:
	rm -f /lib/modules/$(KVER)/extra/helion_ec.ko*
	rm -f /lib/modules/$(KVER)/updates/helion_ec.ko*
	depmod -a $(KVER)

sign: modules
	../packaging/sign-mok.sh "$(PWD)/helion_ec.ko" "$(KVER)"

dkms-install:
	install -d "$(DKMS_SRC)"
	install -m 0644 helion_ec.c helion_ec.h Makefile dkms.conf "$(DKMS_SRC)/"
	install -m 0755 sign-helion-dkms.sh "$(DKMS_SRC)/"
	dkms add -m $(PKG_NAME) -v $(PKG_VER) || true
	dkms build -m $(PKG_NAME) -v $(PKG_VER) -k $(KVER)
	dkms install -m $(PKG_NAME) -v $(PKG_VER) -k $(KVER) --force

dkms-remove:
	dkms remove -m $(PKG_NAME) -v $(PKG_VER) --all || true
	rm -rf "$(DKMS_SRC)"
