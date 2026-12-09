// SPDX-License-Identifier: GPL-2.0
/* Inspect the on-disk extent owner and its chunk, including partial reflinks. */
#include <endian.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <linux/btrfs.h>
#include <linux/btrfs_tree.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <unistd.h>

static void fail(const char *msg)
{
	perror(msg);
	exit(1);
}

static bool item(int fd, uint64_t tree, uint64_t object, unsigned type,
		 uint64_t *offset, void *out, size_t size, size_t capacity)
{
	struct btrfs_ioctl_search_args args = {};
	struct btrfs_ioctl_search_header hdr;

	args.key.tree_id = tree;
	args.key.min_objectid = args.key.max_objectid = object;
	args.key.min_type = args.key.max_type = type;
	args.key.min_offset = *offset;
	args.key.max_offset = args.key.max_transid = UINT64_MAX;
	args.key.nr_items = 1;
	if (ioctl(fd, BTRFS_IOC_TREE_SEARCH, &args))
		fail("tree search");
	if (!args.key.nr_items)
		return false;
	memcpy(&hdr, args.buf, sizeof(hdr));
	if (hdr.objectid != object || hdr.type != type || hdr.len < size) {
		fprintf(stderr, "unexpected tree item length %u for type %u\n", hdr.len, type);
		exit(1);
	}
	if (hdr.len > sizeof(args.buf) - sizeof(hdr))
		exit(1);
	memcpy(out, args.buf + sizeof(hdr), hdr.len < capacity ? hdr.len : capacity);
	*offset = hdr.offset;
	return true;
}

int main(int argc, char **argv)
{
	if (argc < 3)
		return 2;
	int fd = open(argv[1], O_RDONLY);
	struct stat st;
	if (fd < 0 || fstat(fd, &st))
		fail("open/stat");
	if (!strcmp(argv[2], "free-runs")) {
		uint64_t start = 0;
		struct btrfs_chunk chunk;
		while (item(fd, BTRFS_CHUNK_TREE_OBJECTID, BTRFS_FIRST_CHUNK_TREE_OBJECTID,
			    BTRFS_CHUNK_ITEM_KEY, &start, &chunk, sizeof(chunk), sizeof(chunk))) {
			uint64_t flags = le64toh(chunk.type);
			if (flags & BTRFS_BLOCK_GROUP_DATA) {
				struct btrfs_free_space_info info;
				uint64_t len = le64toh(chunk.length);
				if (!item(fd, BTRFS_FREE_SPACE_TREE_OBJECTID, start,
					  BTRFS_FREE_SPACE_INFO_KEY, &len, &info,
					  sizeof(info), sizeof(info)) || len != le64toh(chunk.length))
					return 1;
				printf("GROUP %s %" PRIu64 " %" PRIu64 " %u\n",
				       flags & BTRFS_BLOCK_GROUP_RAID6 ? "raid6" : "other",
				       start, len, le32toh(info.extent_count));
			}
			start++;
		}
		return 0;
	}
	if (!strcmp(argv[2], "refs") && argc == 5) {
		uint64_t addr = strtoull(argv[3], NULL, 0), len = strtoull(argv[4], NULL, 0);
		uint64_t key = len;
		struct btrfs_extent_item ei;
		bool found = item(fd, BTRFS_EXTENT_TREE_OBJECTID, addr, BTRFS_EXTENT_ITEM_KEY,
				  &key, &ei, sizeof(ei), sizeof(ei));
		printf("%" PRIu64 "\n", found && key == len ? (uint64_t)le64toh(ei.refs) : UINT64_C(0));
		return 0;
	}
	uint64_t pos = 0;
	struct btrfs_file_extent_item fe;
	unsigned seen = 0;
	while (item(fd, 0, st.st_ino, BTRFS_EXTENT_DATA_KEY, &pos, &fe, sizeof(fe), sizeof(fe))) {
		uint64_t addr = le64toh(fe.disk_bytenr), len = le64toh(fe.disk_num_bytes);
		uint64_t key = 0;
		struct { struct btrfs_chunk chunk; struct btrfs_stripe rest[15]; } record = {};
		struct btrfs_chunk *chunk = &record.chunk;
		bool mapped = false;
		while (addr && item(fd, BTRFS_CHUNK_TREE_OBJECTID, BTRFS_FIRST_CHUNK_TREE_OBJECTID,
				    BTRFS_CHUNK_ITEM_KEY, &key, &record, sizeof(*chunk), sizeof(record))) {
			if (key <= addr && addr - key < le64toh(chunk->length)) {
				unsigned bit;
				uint64_t flags = le64toh(chunk->type);
				if (flags & BTRFS_BLOCK_GROUP_RAID6) {
					uint64_t width = (le16toh(chunk->num_stripes) - 2) * le64toh(chunk->stripe_len);
					if (!width || (addr - key) % width || len % width) {
						fprintf(stderr, "partial parity owner\n");
						return 1;
					}
					if (!strcmp(argv[2], "layout") && pos == 0) {
						unsigned n = le16toh(chunk->num_stripes);
						uint64_t row = (addr - key) / width;
						if (n > 16)
							return 1;
						for (unsigned j = 0; j < n; j++) {
							unsigned col = (j + row) % n;
							struct btrfs_stripe stripe;
							memcpy(&stripe, (const char *)&record +
							       __builtin_offsetof(struct btrfs_chunk, stripe) +
							       col * sizeof(stripe), sizeof(stripe));
							printf("COLUMN %u %" PRIu64 " %" PRIu64 " %" PRIu64 "\n",
							       j, (uint64_t)le64toh(stripe.devid),
							       (uint64_t)le64toh(stripe.offset) + row * le64toh(chunk->stripe_len),
							       (uint64_t)le64toh(chunk->stripe_len));
						}
					}
					bit = 1;
				} else if (flags & BTRFS_BLOCK_GROUP_RAID1C3)
					bit = 2;
				else
					return 1;
				printf("%s %" PRIu64 " %" PRIu64 " %" PRIu64 "\n",
				       bit == 1 ? "raid6" : "raid1c3", addr, len, pos);
				seen |= bit;
				mapped = true;
				break;
			}
			key++;
		}
		if (addr && !mapped)
			return 1;
		pos++;
	}
	return !(seen && (!strcmp(argv[2], "any") || !strcmp(argv[2], "layout") ||
			 (seen == 1 && !strcmp(argv[2], "raid6")) ||
			 (seen == 2 && !strcmp(argv[2], "raid1c3")) ||
			 (seen == 3 && !strcmp(argv[2], "mixed"))));
}
