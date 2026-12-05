package main

import (
	"context"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"time"
)

// replacedEvery is how often a server that watches its program checks
// it (--until-replaced).
const replacedEvery = time.Minute

// pathList is the repeatable --until-replaced flag.
type pathList []string

func (p *pathList) String() string { return strings.Join(*p, ",") }

func (p *pathList) Set(v string) error {
	*p = append(*p, v)
	return nil
}

// fileID is what tells a file from the one that replaced it: where its
// links lead, its device and inode, its size and its modification time.
// The zero value stands for a path that leads to no file.
type fileID struct {
	target   string
	dev, ino uint64
	size     int64
	modNanos int64
}

func identify(path string) fileID {
	target, err := filepath.EvalSymlinks(path)
	if err != nil {
		return fileID{}
	}
	fi, err := os.Stat(target)
	if err != nil {
		return fileID{}
	}
	id := fileID{target: target, size: fi.Size(), modNanos: fi.ModTime().UnixNano()}
	if st, ok := fi.Sys().(*syscall.Stat_t); ok {
		id.dev, id.ino = uint64(st.Dev), st.Ino
	}
	return id
}

// watchReplaced sends one of paths on the channel it returns once that
// path has been replaced or removed: an upgrade installed another
// program there, a build wrote it again, the link moved to another
// file, or the file is gone. A change counts when it is the same at two
// checks in a row, so a file still being written is not taken for the
// new one, and a file back as it started is no change. Nothing is sent
// when ctx ends first.
func watchReplaced(ctx context.Context, paths []string, every time.Duration) <-chan string {
	return watchIDs(ctx, paths, every, identify)
}

// watchIDs is watchReplaced with a path's identity as id gives it.
func watchIDs(ctx context.Context, paths []string, every time.Duration, id func(string) fileID) <-chan string {
	replaced := make(chan string, 1)
	start := make([]fileID, len(paths))
	for i, p := range paths {
		start[i] = id(p)
	}
	go func() {
		pending := slices.Clone(start)
		ticker := time.NewTicker(every)
		defer ticker.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-ticker.C:
			}
			for i, p := range paths {
				now := id(p)
				if now != start[i] && now == pending[i] {
					replaced <- p
					return
				}
				pending[i] = now
			}
		}
	}()
	return replaced
}
