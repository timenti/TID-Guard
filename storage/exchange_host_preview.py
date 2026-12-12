"""Bounded local rendering of a pinned Windows source over the paired USB link."""
from contextlib import contextmanager
import os
import tempfile

from exchange_core import fail
from exchange_preview import Previews, TEXT_EXTENSIONS, TEXT_LIMIT
from pathlib import Path

MAX_REMOTE_PREVIEW = 128 * 1024 * 1024


class HostPreviews(Previews):
    def __init__(self, provider, **kwargs):
        super().__init__(provider.builtin_store, **kwargs)
        self.provider = provider
        self.cache = provider.meta / 'previews'

    @contextmanager
    def _guard(self):
        self.provider._paired()
        with self.store.reservation(MAX_REMOTE_PREVIEW):
            yield

    def _source(self, oid, authorized):
        if not authorized(): fail('unauthorized', 'Требуется вход')
        info = self.provider.object_info(oid)
        text = Path(info['name']).suffix.casefold() in TEXT_EXTENSIONS
        count = min(info['size'], TEXT_LIMIT + 4) if text else info['size']
        if count > MAX_REMOTE_PREVIEW:
            fail('preview_too_large', 'Файл на ПК слишком велик для предпросмотра; скачайте оригинал')
        with tempfile.TemporaryFile(dir=self.store.staging) as stream:
            for block in self.provider.iter_download(object_id=oid, end=count, still_authorized=authorized):
                stream.write(block)
            stream.flush()
            stream.seek(0)
            fd = os.dup(stream.fileno())
        try:
            row = dict(info, sha=info.get('revision') or info['sha'])
            self._check(row, fd, authorized)
            return row, fd
        except BaseException:
            os.close(fd)
            raise

    def _check(self, row, source, authorized):
        if not authorized(): fail('unauthorized', 'Доступ к предпросмотру отозван')
        self.provider._paired()
        current = self.provider.object_info(row['id'])
        if current['size'] != row['size'] or (current.get('revision') or current['sha']) != row['sha']:
            fail('file_changed', 'Файл на ПК изменился')

    def _live_cache_keys(self, keys):
        # Every hit is revalidated against the live, paired source by _source
        # and _check. Normal cache byte/entry limits reclaim obsolete revisions.
        return set(keys)
