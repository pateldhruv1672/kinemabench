"""Writes telemetry to Parquet or HDF5 on its own thread."""

from __future__ import annotations

import json
import os
import queue
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Protocol

import h5py
import numpy as np
import numpy.typing as npt
import pyarrow as pa
import pyarrow.parquet as pq

from . import protocol as p

Block = Mapping[str, npt.NDArray[Any]]
COLUMNS: dict[str, str] = {
    "t_s": "f8",
    "host_ns": "i8",
    "device_us": "i8",
    "seq": "u4",
    "status": "u4",
    **{f"position_{a}_mm": "f8" for a in range(p.AXES)},
    **{f"velocity_{a}_mm_s": "f8" for a in range(p.AXES)},
    **{f"current_{a}_ma": "i2" for a in range(p.AXES)},
    **{f"adc_{i}": "i2" for i in range(p.SENSORS)},
}
FORMATS = {"parquet": ".parquet", "hdf5": ".h5"}
ROW_GROUP = 5000
MAX_PENDING = 2000


class Writer(Protocol):
    def write(self, block: Block) -> None: ...
    def close(self) -> None: ...


class ParquetWriter:
    def __init__(self, path: Path, metadata: dict[str, Any]) -> None:
        fields = [(name, pa.from_numpy_dtype(np.dtype(kind))) for name, kind in COLUMNS.items()]
        self._schema = pa.schema(fields, metadata={"kinemabench": json.dumps(metadata)})
        self._writer = pq.ParquetWriter(path, self._schema, compression="zstd")
        self._blocks: list[Block] = []
        self._rows = 0

    def write(self, block: Block) -> None:
        self._blocks.append(block)
        self._rows += len(block["t_s"])
        if self._rows >= ROW_GROUP:
            self._flush()

    def _flush(self) -> None:
        if self._rows:
            arrays = [np.concatenate([b[name] for b in self._blocks]) for name in COLUMNS]
            self._writer.write_table(pa.table(arrays, schema=self._schema))
        self._blocks, self._rows = [], 0

    def close(self) -> None:
        try:
            self._flush()
        finally:
            self._writer.close()


class Hdf5Writer:
    def __init__(self, path: Path, metadata: dict[str, Any]) -> None:
        self._file = h5py.File(path, "w")
        self._file.attrs["kinemabench"] = json.dumps(metadata)
        for name, kind in COLUMNS.items():
            self._file.create_dataset(
                name, shape=(0,), maxshape=(None,), dtype=kind, chunks=(4096,), compression="gzip",
                compression_opts=1, shuffle=True,
            )  # fmt: skip

    def write(self, block: Block) -> None:
        for name in COLUMNS:
            data = self._file[name]
            start = len(data)
            data.resize((start + len(block[name]),))
            data[start:] = block[name]

    def close(self) -> None:
        self._file.close()


WRITERS: dict[str, type[ParquetWriter] | type[Hdf5Writer]] = {
    "parquet": ParquetWriter,
    "hdf5": Hdf5Writer,
}


class Recorder:
    """One recording. The file appears under its final name only once complete."""

    def __init__(self, folder: Path, name: str, fmt: str, metadata: dict[str, Any]) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.path = folder / f"{name}{FORMATS[fmt]}"
        if self.path.exists():
            raise ValueError(f"{self.path.name} already exists")
        self._partial = self.path.with_name(self.path.name + ".partial")
        self._writer: Writer = WRITERS[fmt](self._partial, metadata)
        self._queue: queue.Queue[Block | None] = queue.Queue(MAX_PENDING)
        self.samples = 0
        self.error: str | None = None
        self._thread = threading.Thread(target=self._run, name="recorder")
        self._thread.start()

    def write(self, block: Block) -> None:
        """Never blocks the control loop. A disk that cannot keep up is an error."""
        if self.error is not None:
            return
        try:
            self._queue.put_nowait(block)
            self.samples += len(block["t_s"])
        except queue.Full:
            self.error = "the disk is too slow for this data rate"

    def finish(self) -> Path:
        self._queue.put(None)
        self._thread.join()
        if self.error is not None:
            raise OSError(f"recording is incomplete: {self.error} ({self._partial.name} kept)")
        os.replace(self._partial, self.path)
        return self.path

    def _run(self) -> None:
        while (block := self._queue.get()) is not None:
            if self.error is None:
                try:
                    self._writer.write(block)
                except Exception as error:  # whatever it is, the file is incomplete
                    self.error = str(error) or type(error).__name__
        try:
            self._writer.close()
        except Exception as error:
            self.error = self.error or str(error) or type(error).__name__
