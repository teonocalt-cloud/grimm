# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 GR!MM contributors
"""The FM-1's USB-MIDI ports on Windows without mido / python-rtmidi: Windows' own MIDI (winmm.dll) through ctypes,
nothing to install. The same backend as fm1_install.py's MidoBackend (input_names, output_names, open -> a link with
send, read, drain, lost, close), SysEx only (what the tools speak). fm1_install.py, fm1_sample_upload.py and
fm1_cpu.py take it when mido is not there.

A port's name is as mido gives it on Windows ("FM-1 0", "FM-1 1": the device's name and its number), so --port and
pair_output work the same."""
import ctypes
import queue
import sys
import threading
import time
from ctypes import wintypes

MAXPNAMELEN = 32
CALLBACK_FUNCTION = 0x00030000
MIM_OPEN, MIM_CLOSE, MIM_LONGDATA, MIM_LONGERROR = 0x3C1, 0x3C2, 0x3C4, 0x3C6
MHDR_DONE = 0x00000001
NBUF, BUFLEN = 8, 4096                          # (a reply is at most ~600 bytes: MAXDATA 512 packed in 7 bits)


class MIDIHDR(ctypes.Structure):
    _fields_ = [("lpData", ctypes.c_void_p), ("dwBufferLength", wintypes.DWORD), ("dwBytesRecorded", wintypes.DWORD),
                ("dwUser", ctypes.c_size_t), ("dwFlags", wintypes.DWORD), ("lpNext", ctypes.c_void_p),
                ("reserved", ctypes.c_size_t), ("dwOffset", wintypes.DWORD), ("dwReserved", ctypes.c_size_t * 8)]


class MIDIINCAPSW(ctypes.Structure):
    _fields_ = [("wMid", wintypes.WORD), ("wPid", wintypes.WORD), ("vDriverVersion", wintypes.UINT),
                ("szPname", wintypes.WCHAR * MAXPNAMELEN), ("dwSupport", wintypes.DWORD)]


class MIDIOUTCAPSW(ctypes.Structure):
    _fields_ = [("wMid", wintypes.WORD), ("wPid", wintypes.WORD), ("vDriverVersion", wintypes.UINT),
                ("szPname", wintypes.WCHAR * MAXPNAMELEN), ("wTechnology", wintypes.WORD), ("wVoices", wintypes.WORD),
                ("wNotes", wintypes.WORD), ("wChannelMask", wintypes.WORD), ("dwSupport", wintypes.DWORD)]


if sys.platform == "win32":
    _PROC = ctypes.WINFUNCTYPE(None, ctypes.c_void_p, wintypes.UINT, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t)
else:                                           # (the tests: a fake winmm)
    _PROC = ctypes.CFUNCTYPE(None, ctypes.c_void_p, wintypes.UINT, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t)


def load_winmm():
    w = ctypes.WinDLL("winmm")
    H, P, U = ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), wintypes.UINT
    sig = {"midiInGetNumDevs": ([], U), "midiOutGetNumDevs": ([], U),
           "midiInGetDevCapsW": ([ctypes.c_size_t, ctypes.c_void_p, U], U),
           "midiOutGetDevCapsW": ([ctypes.c_size_t, ctypes.c_void_p, U], U),
           "midiInOpen": ([P, U, ctypes.c_size_t, ctypes.c_size_t, wintypes.DWORD], U),
           "midiInStart": ([H], U), "midiInStop": ([H], U), "midiInReset": ([H], U), "midiInClose": ([H], U),
           "midiInPrepareHeader": ([H, ctypes.c_void_p, U], U), "midiInUnprepareHeader": ([H, ctypes.c_void_p, U], U),
           "midiInAddBuffer": ([H, ctypes.c_void_p, U], U),
           "midiOutOpen": ([P, U, ctypes.c_size_t, ctypes.c_size_t, wintypes.DWORD], U),
           "midiOutClose": ([H], U), "midiOutReset": ([H], U),
           "midiOutPrepareHeader": ([H, ctypes.c_void_p, U], U), "midiOutUnprepareHeader": ([H, ctypes.c_void_p, U], U),
           "midiOutLongMsg": ([H, ctypes.c_void_p, U], U)}
    for name, (args, res) in sig.items():
        f = getattr(w, name)
        f.argtypes, f.restype = args, res
    return w


def _names(count, caps, struct):
    out = []
    for i in range(count()):
        c = struct()
        out.append(f"{c.szPname} {i}" if caps(i, ctypes.byref(c), ctypes.sizeof(c)) == 0 else f"? {i}")
    return out


class WinMMLink:
    """one MIDI in/out pair with a SysEx queue"""

    def __init__(self, backend, in_name, out_name):
        self.backend, self.name, self.w = backend, in_name, backend.w
        self.q, self.free = queue.Queue(), queue.Queue()
        self.closing, self.part = False, bytearray()
        self.hin, self.hout = ctypes.c_void_p(), ctypes.c_void_p()
        self.cb = _PROC(self._cb)               # (kept: Windows calls it as long as the port is open)
        ins, outs = backend.input_names(), backend.output_names()
        if in_name not in ins or out_name not in outs:
            raise OSError(f"no MIDI port {in_name if in_name not in ins else out_name}")
        if self.w.midiInOpen(ctypes.byref(self.hin), ins.index(in_name), ctypes.cast(self.cb, ctypes.c_void_p).value,
                             0, CALLBACK_FUNCTION):
            raise OSError(f"{in_name}: cannot open it (another program using it?)")
        if self.w.midiOutOpen(ctypes.byref(self.hout), outs.index(out_name), 0, 0, 0):
            self.w.midiInClose(self.hin)
            raise OSError(f"{out_name}: cannot open it (another program using it?)")
        self.bufs = [ctypes.create_string_buffer(BUFLEN) for _ in range(NBUF)]
        self.hdrs = [MIDIHDR() for _ in range(NBUF)]
        for b, h in zip(self.bufs, self.hdrs):
            h.lpData, h.dwBufferLength, h.dwFlags = ctypes.cast(b, ctypes.c_void_p).value, BUFLEN, 0
            self.w.midiInPrepareHeader(self.hin, ctypes.byref(h), ctypes.sizeof(h))
            self.w.midiInAddBuffer(self.hin, ctypes.byref(h), ctypes.sizeof(h))
        self.addr = {ctypes.addressof(h): k for k, h in enumerate(self.hdrs)}
        self.th = threading.Thread(target=self._refill, name="winmm-sysex", daemon=True)
        self.th.start()
        self.w.midiInStart(self.hin)
        time.sleep(0.3)                         # (a message sent just after opening may be dropped)

    def _cb(self, h, msg, inst, p1, p2):        # (winmm's thread: copy, hand the buffer back by the other thread)
        if msg not in (MIM_LONGDATA, MIM_LONGERROR):
            return
        k = self.addr.get(p1)
        if k is None:
            return
        hd = self.hdrs[k]
        data = ctypes.string_at(hd.lpData, hd.dwBytesRecorded) if hd.dwBytesRecorded else b""
        self.free.put((k, data))

    def _refill(self):
        while True:
            k, data = self.free.get()
            if k < 0:
                return
            for b in data:                      # (a SysEx may come in pieces: F0 .. F7 put together)
                if b == 0xF0:
                    self.part = bytearray([b])
                elif self.part:
                    self.part.append(b)
                    if b == 0xF7:
                        self.q.put(bytes(self.part))
                        self.part = bytearray()
            if not self.closing:
                h = self.hdrs[k]
                h.dwBytesRecorded = 0
                self.w.midiInAddBuffer(self.hin, ctypes.byref(h), ctypes.sizeof(h))

    @property
    def lost(self):
        return self.name not in self.backend.input_names()

    def send(self, pkt):
        buf = ctypes.create_string_buffer(bytes(pkt), len(pkt))
        h = MIDIHDR()
        h.lpData, h.dwBufferLength, h.dwFlags = ctypes.cast(buf, ctypes.c_void_p).value, len(pkt), 0
        if self.w.midiOutPrepareHeader(self.hout, ctypes.byref(h), ctypes.sizeof(h)):
            return False
        ok = self.w.midiOutLongMsg(self.hout, ctypes.byref(h), ctypes.sizeof(h)) == 0
        end = time.monotonic() + 2.0
        while ok and not (h.dwFlags & MHDR_DONE) and time.monotonic() < end:
            time.sleep(0.0005)
        ok = ok and bool(h.dwFlags & MHDR_DONE)
        if not ok:
            self.w.midiOutReset(self.hout)      # (gives the buffer back, so it can be let go)
        self.w.midiOutUnprepareHeader(self.hout, ctypes.byref(h), ctypes.sizeof(h))
        return ok

    def read(self, timeout):
        try:
            return self.q.get(timeout=max(timeout, 0))
        except queue.Empty:
            return None

    def drain(self):
        while not self.q.empty():
            self.q.get_nowait()

    def close(self):
        if self.closing:
            return
        self.closing = True
        self.w.midiInStop(self.hin)
        self.w.midiInReset(self.hin)            # (the buffers come back, marked done)
        time.sleep(0.05)
        self.free.put((-1, b""))
        self.th.join(1.0)
        for h in self.hdrs:
            self.w.midiInUnprepareHeader(self.hin, ctypes.byref(h), ctypes.sizeof(h))
        self.w.midiInClose(self.hin)
        self.w.midiOutReset(self.hout)
        self.w.midiOutClose(self.hout)


class WinMMBackend:
    def __init__(self, winmm=None):
        if winmm is None and sys.platform != "win32":
            raise ImportError("winmm: Windows only")
        self.w = winmm or load_winmm()

    def input_names(self):
        return _names(self.w.midiInGetNumDevs, self.w.midiInGetDevCapsW, MIDIINCAPSW)

    def output_names(self):
        return _names(self.w.midiOutGetNumDevs, self.w.midiOutGetDevCapsW, MIDIOUTCAPSW)

    def open(self, in_name, out_name):
        return WinMMLink(self, in_name, out_name)


def backend():
    """mido's when it is there (any system), else Windows' own (winmm); ImportError if neither"""
    try:
        import mido
        mido.get_input_names()                  # (mido without python-rtmidi imports, then fails here)
        import fm1_install
        return fm1_install.MidoBackend()
    except Exception:
        return WinMMBackend()
