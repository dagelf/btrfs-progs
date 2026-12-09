// SPDX-License-Identifier: GPL-2.0
/* Exercise encoded write through its public ioctl, bypassing kernel compression. */
#include <fcntl.h>
#include <linux/btrfs.h>
#include <stdio.h>
#include <sys/ioctl.h>
#include <sys/uio.h>
#include <unistd.h>

int main(int argc, char **argv)
{
	unsigned char payload[131072];
	struct iovec iov = { .iov_base = payload };
	struct btrfs_ioctl_encoded_io_args args = {
		.iov = &iov, .iovcnt = 1, .len = 131072, .unencoded_len = 131072,
		.compression = BTRFS_ENCODED_IO_COMPRESSION_ZLIB,
	};
	if (argc != 2)
		return 2;
	iov.iov_len = fread(payload, 1, sizeof(payload), stdin);
	if (!feof(stdin) || ferror(stdin) || !iov.iov_len) {
		fprintf(stderr, "fixture must encode to between 1 and 131071 bytes\n");
		return 1;
	}
	int fd = open(argv[1], O_CREAT | O_EXCL | O_WRONLY, 0600);
	if (fd < 0 || ioctl(fd, BTRFS_IOC_ENCODED_WRITE, &args) < 0 ||
	    fsync(fd) || close(fd)) {
		perror("encoded write");
		return 1;
	}
	return 0;
}
