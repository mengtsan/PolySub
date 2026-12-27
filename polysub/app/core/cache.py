"""SQLite 字幕快取（03 §6）。執行緒安全：每個操作都持有同一把鎖。"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS videos(id TEXT PRIMARY KEY, path TEXT, duration REAL,
    src_lang TEXT, src_lang_locked INTEGER DEFAULT 0, added_at INTEGER);
CREATE TABLE IF NOT EXISTS asr_segments(id INTEGER PRIMARY KEY, video_id TEXT, start REAL,
    end REAL, text TEXT, words_json TEXT, model TEXT, mode TEXT);
CREATE INDEX IF NOT EXISTS asr_seg_v ON asr_segments(video_id, start);
CREATE TABLE IF NOT EXISTS lines(id INTEGER PRIMARY KEY, video_id TEXT, start REAL, end REAL,
    src_text TEXT, model TEXT);
CREATE INDEX IF NOT EXISTS lines_v ON lines(video_id, start);
CREATE TABLE IF NOT EXISTS translations(line_id INTEGER, lang TEXT, text TEXT, model TEXT,
    status TEXT, updated_at INTEGER, PRIMARY KEY(line_id, lang));
CREATE TABLE IF NOT EXISTS coverage(video_id TEXT, kind TEXT, t0 REAL, t1 REAL);
CREATE INDEX IF NOT EXISTS coverage_v ON coverage(video_id, kind);
CREATE TABLE IF NOT EXISTS tracks(video_id TEXT, lang TEXT, role TEXT,
    PRIMARY KEY(video_id, lang));
CREATE TABLE IF NOT EXISTS glossary(scope TEXT, src TEXT, dst_lang TEXT, dst TEXT,
    PRIMARY KEY(scope, src, dst_lang));
CREATE VIRTUAL TABLE IF NOT EXISTS lines_fts USING fts5(src_text, content='lines',
    content_rowid='id');
CREATE TRIGGER IF NOT EXISTS lines_ai AFTER INSERT ON lines BEGIN
  INSERT INTO lines_fts(rowid, src_text) VALUES (new.id, new.src_text); END;
CREATE TRIGGER IF NOT EXISTS lines_ad AFTER DELETE ON lines BEGIN
  INSERT INTO lines_fts(lines_fts, rowid, src_text) VALUES('delete', old.id, old.src_text); END;
CREATE TRIGGER IF NOT EXISTS lines_au AFTER UPDATE ON lines BEGIN
  INSERT INTO lines_fts(lines_fts, rowid, src_text) VALUES('delete', old.id, old.src_text);
  INSERT INTO lines_fts(rowid, src_text) VALUES (new.id, new.src_text); END;
"""


def video_id(path: str | os.PathLike) -> str:
    """sha1(檔案大小 + 前 1MB + 後 1MB)：大檔也只讀 2 MB，換位置或改名仍然認得。"""
    p = Path(path)
    size = p.stat().st_size
    h = hashlib.sha1(str(size).encode())
    with open(p, "rb") as f:
        h.update(f.read(1 << 20))
        if size > 2 << 20:
            f.seek(-(1 << 20), os.SEEK_END)
            h.update(f.read(1 << 20))
    return h.hexdigest()


class Cache:
    def __init__(self, path: str | os.PathLike):
        self.path = str(path)
        self._lock = threading.RLock()
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        self._migrate()
        self.db.commit()

    # 既有資料庫缺少的欄位就補上（舊版或其他工具建立的 cache.db）
    COLUMNS = {
        "videos": {"src_lang": "TEXT", "src_lang_locked": "INTEGER DEFAULT 0", "added_at": "INTEGER"},
        "asr_segments": {"words_json": "TEXT", "model": "TEXT", "mode": "TEXT"},
        "lines": {"model": "TEXT"},
        "translations": {"model": "TEXT", "status": "TEXT DEFAULT 'ok'", "updated_at": "INTEGER"},
    }

    def _migrate(self):
        for table, cols in self.COLUMNS.items():
            have = {r[1] for r in self.db.execute(f"PRAGMA table_info({table})")}
            for col, decl in cols.items():
                if col not in have:
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
        self.db.commit()

    def close(self):
        with self._lock:
            self.db.close()

    def _x(self, sql, args=()):
        with self._lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            return cur

    def _q(self, sql, args=()):
        with self._lock:
            return self.db.execute(sql, args).fetchall()

    # --- videos ---
    def upsert_video(self, vid: str, path: str, duration: float | None):
        with self._lock:
            row = self.db.execute("SELECT id FROM videos WHERE id=?", (vid,)).fetchone()
            if row:
                self.db.execute("UPDATE videos SET path=?, duration=COALESCE(?, duration) "
                                "WHERE id=?", (path, duration, vid))
            else:
                self.db.execute("INSERT INTO videos VALUES(?,?,?,?,?,?)",
                                (vid, path, duration, None, 0, int(time.time())))
            self.db.commit()

    def get_video(self, vid: str) -> dict | None:
        r = self._q("SELECT id, path, duration, src_lang, src_lang_locked FROM videos WHERE id=?",
                    (vid,))
        if not r:
            return None
        k = ("id", "path", "duration", "src_lang", "src_lang_locked")
        return dict(zip(k, r[0]))

    def set_src_lang(self, vid: str, lang: str | None, locked: bool):
        self._x("UPDATE videos SET src_lang=?, src_lang_locked=? WHERE id=?",
                (lang, int(locked), vid))

    def set_duration(self, vid: str, duration: float):
        self._x("UPDATE videos SET duration=? WHERE id=?", (duration, vid))

    # --- segments / lines ---
    def add_segments(self, vid: str, segs: list[dict], model: str, mode: str):
        with self._lock:
            self.db.executemany(
                "INSERT INTO asr_segments(video_id,start,end,text,words_json,model,mode) "
                "VALUES(?,?,?,?,?,?,?)",
                [(vid, s["start"], s["end"], s["text"], json.dumps(s.get("words") or [],
                                                                   ensure_ascii=False),
                  model, mode) for s in segs])
            self.db.commit()

    def add_lines(self, vid: str, lines: list, model: str) -> list[int]:
        ids = []
        with self._lock:
            for ln in lines:
                cur = self.db.execute(
                    "INSERT INTO lines(video_id,start,end,src_text,model) VALUES(?,?,?,?,?)",
                    (vid, ln.start, ln.end, ln.text, model))
                ids.append(cur.lastrowid)
            self.db.commit()
        return ids

    def delete_range(self, vid: str, t0: float, t1: float, keep_manual: bool = True) -> list[int]:
        """刪掉 [t0, t1) 內開始的行與辨識段（重跑用）；有人工修正譯文的行保留。"""
        with self._lock:
            ids = [r[0] for r in self.db.execute(
                "SELECT id FROM lines WHERE video_id=? AND start>=? AND start<?",
                (vid, t0, t1))]
            if keep_manual and ids:
                manual = {r[0] for r in self.db.execute(
                    f"SELECT line_id FROM translations WHERE status='manual' AND line_id IN "
                    f"({','.join('?' * len(ids))})", ids)}
                ids = [i for i in ids if i not in manual]
            for i in ids:
                self.db.execute("DELETE FROM translations WHERE line_id=?", (i,))
                self.db.execute("DELETE FROM lines WHERE id=?", (i,))
            self.db.execute("DELETE FROM asr_segments WHERE video_id=? AND start>=? AND start<?",
                            (vid, t0, t1))
            self.db.commit()
        return ids

    def lines(self, vid: str) -> list[tuple]:
        return self._q("SELECT id, start, end, src_text FROM lines WHERE video_id=? "
                       "ORDER BY start", (vid,))

    def update_line_ends(self, items: list[tuple[int, float]]):
        with self._lock:
            self.db.executemany("UPDATE lines SET end=? WHERE id=?", [(e, i) for i, e in items])
            self.db.commit()

    def update_line_text(self, line_id: int, text: str):
        self._x("UPDATE lines SET src_text=? WHERE id=?", (text, line_id))

    # --- translations ---
    def put_translations(self, lang: str, items: dict[int, tuple[str, str]], model: str):
        now = int(time.time())
        with self._lock:
            for lid, (text, status) in items.items():
                row = self.db.execute("SELECT status FROM translations WHERE line_id=? AND lang=?",
                                      (lid, lang)).fetchone()
                if row and row[0] == "manual" and status != "manual":
                    continue      # 人工修正永遠不被覆蓋
                self.db.execute("INSERT OR REPLACE INTO translations VALUES(?,?,?,?,?,?)",
                                (lid, lang, text, model, status, now))
            self.db.commit()

    def translations(self, vid: str, lang: str) -> dict[int, tuple[str, str]]:
        rows = self._q("SELECT t.line_id, t.text, t.status FROM translations t JOIN lines l "
                       "ON l.id=t.line_id WHERE l.video_id=? AND t.lang=?", (vid, lang))
        return {r[0]: (r[1], r[2]) for r in rows}

    def delete_translations(self, line_ids: list[int], lang: str, keep_manual: bool = True):
        with self._lock:
            for i in line_ids:
                self.db.execute("DELETE FROM translations WHERE line_id=? AND lang=?"
                                + (" AND status!='manual'" if keep_manual else ""), (i, lang))
            self.db.commit()

    # --- coverage ---
    def save_coverage(self, vid: str, kind: str, intervals: list[tuple[float, float]]):
        with self._lock:
            self.db.execute("DELETE FROM coverage WHERE video_id=? AND kind=?", (vid, kind))
            self.db.executemany("INSERT INTO coverage VALUES(?,?,?,?)",
                                [(vid, kind, a, b) for a, b in intervals])
            self.db.commit()

    def coverage(self, vid: str, kind: str) -> list[tuple[float, float]]:
        return [(a, b) for a, b in self._q(
            "SELECT t0, t1 FROM coverage WHERE video_id=? AND kind=? ORDER BY t0", (vid, kind))]

    # --- tracks ---
    def tracks(self, vid: str) -> dict[str, str]:
        return {l: r for l, r in self._q("SELECT lang, role FROM tracks WHERE video_id=?", (vid,))}

    def set_track(self, vid: str, lang: str, role: str):
        self._x("INSERT OR REPLACE INTO tracks VALUES(?,?,?)", (vid, lang, role))

    def remove_track(self, vid: str, lang: str):
        self._x("DELETE FROM tracks WHERE video_id=? AND lang=?", (vid, lang))

    # --- glossary ---
    def glossary(self, scope: str, dst_lang: str | None = None) -> list[tuple[str, str, str]]:
        if dst_lang:
            return self._q("SELECT src, dst_lang, dst FROM glossary WHERE scope=? AND dst_lang=?",
                           (scope, dst_lang))
        return self._q("SELECT src, dst_lang, dst FROM glossary WHERE scope=? ORDER BY src",
                       (scope,))

    def set_glossary(self, scope: str, src: str, dst_lang: str, dst: str):
        self._x("INSERT OR REPLACE INTO glossary VALUES(?,?,?,?)", (scope, src, dst_lang, dst))

    def delete_glossary(self, scope: str, src: str, dst_lang: str):
        self._x("DELETE FROM glossary WHERE scope=? AND src=? AND dst_lang=?",
                (scope, src, dst_lang))

    # --- 搜尋 ---
    def search(self, query: str, limit: int = 200) -> list[tuple]:
        """FTS5 搜尋字幕原文與譯文；回傳 (video_id, path, line_id, start, text)。"""
        q = query.strip()
        if not q:
            return []
        out = []
        fts = '"' + q.replace('"', '""') + '"'
        try:
            out = self._q("SELECT l.video_id, v.path, l.id, l.start, l.src_text FROM lines_fts f "
                          "JOIN lines l ON l.id=f.rowid JOIN videos v ON v.id=l.video_id "
                          "WHERE lines_fts MATCH ? LIMIT ?", (fts, limit))
        except sqlite3.OperationalError:
            out = []
        # FTS5 預設斷詞對 CJK 不友善：再用 LIKE 補上原文與譯文
        like = f"%{q}%"
        out += self._q("SELECT l.video_id, v.path, l.id, l.start, l.src_text FROM lines l "
                       "JOIN videos v ON v.id=l.video_id WHERE l.src_text LIKE ? LIMIT ?",
                       (like, limit))
        out += self._q("SELECT l.video_id, v.path, l.id, l.start, t.text FROM translations t "
                       "JOIN lines l ON l.id=t.line_id JOIN videos v ON v.id=l.video_id "
                       "WHERE t.text LIKE ? LIMIT ?", (like, limit))
        seen, uniq = set(), []
        for r in out:
            if r[2] not in seen:
                seen.add(r[2])
                uniq.append(r)
        return uniq[:limit]

    def videos_matching_name(self, query: str) -> list[tuple]:
        return self._q("SELECT id, path FROM videos WHERE path LIKE ?", (f"%{query}%",))

    def find_by_path(self, path: str) -> dict | None:
        r = self._q("SELECT id FROM videos WHERE path=?", (path,))
        return self.get_video(r[0][0]) if r else None
