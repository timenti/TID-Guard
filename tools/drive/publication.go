package vfs

import (
    "errors"
    "time"
)

// A Windows CloseHandle can return while WinFsp is still draining Release.
// Streamed overwrites retain the old fs.Object until PUT succeeds. Do not
// build the next handle from that stale Object (including its old length).
// No global locks, disk copies, credential changes or retrying failed PUTs.
type tidPublication struct {
    done chan struct{}
    err error
}

// Snapshot under File.mu. Never wait with the file or directory locked.
// Await only writers of this inode, and recheck after each completion.
func (f *File) awaitTIDPublication() error {
    var deadline <-chan time.Time
    for {
        var pending *tidPublication
        f.mu.RLock()
        for _, h := range f.writers {
            if w, ok := h.(*WriteFileHandle); ok {
                pending = w.tid
                break
            }
        }
        f.mu.RUnlock()
        if pending == nil { return nil }
        if deadline == nil {
            timer := time.NewTimer(25*time.Second)
            defer timer.Stop()
            deadline = timer.C
        }
        select {
        case <-pending.done:
            if pending.err != nil { return errors.New("previous streaming upload failed") }
        case <-deadline:
            return errors.New("streaming upload still pending")
        case <-f.ctx.Done():
            return f.ctx.Err()
        }
    }
}

