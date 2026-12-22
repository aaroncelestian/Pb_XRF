"""Read Oxford/Horiba INCA .ipj projects and match renamed spectra to standards."""

from __future__ import annotations

import os
import re
import struct
from collections import OrderedDict

import numpy as np
import pandas as pd

try:
    import olefile
except ImportError:  # pragma: no cover - handled by GUI with a clear message
    olefile = None


OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
SUM_SPECTRUM_NAMES = {"sum spectrum", "sum", "sumspectrum"}


def olefile_available():
    return olefile is not None


def is_ipj_file(path):
    if not path or not os.path.isfile(path):
        return False
    try:
        with open(path, "rb") as handle:
            return handle.read(8) == OLE_MAGIC
    except OSError:
        return False


def normalize_standard_name(name):
    """Treat Till 1, Till-1, Till_1, and till1 as the same standard."""
    if name is None:
        return ""
    text = str(name).strip().lower()
    text = text.replace("_", " ").replace("-", " ")
    text = re.sub(r"[^a-z0-9]+", "", text)
    return text


def spectrum_root_name(label):
    """Return the standard root from a renamed spectrum label.

    Till-1_1 -> Till-1
    NIST_2586_3 -> NIST_2586
    Till-1 -> Till-1
    """
    text = str(label or "").strip()
    match = re.match(r"^(.*)_(\d+)$", text)
    if match and match.group(1).strip():
        return match.group(1).strip()
    return text


def match_standard_name(query, candidates):
    """Find a candidate whose normalized name matches query."""
    target = normalize_standard_name(query)
    if not target:
        return None
    for candidate in candidates:
        if normalize_standard_name(candidate) == target:
            return candidate
    return None


def _require_olefile():
    if olefile is None:
        raise ImportError(
            "Reading .ipj files requires the olefile package. "
            "Install it with: pip install olefile"
        )


def _length_prefixed_strings(data, encoding="latin-1"):
    """Collect length-prefixed ASCII/latin-1 strings from an INCA stream."""
    found = []
    i = 0
    n = len(data)
    while i + 2 <= n:
        length = struct.unpack_from("<H", data, i)[0]
        if 1 <= length <= 120 and i + 2 + length <= n:
            chunk = data[i + 2 : i + 2 + length]
            if chunk and all(32 <= byte < 127 for byte in chunk):
                text = chunk.decode(encoding).strip()
                if text:
                    found.append(text)
                    i += 2 + length
                    continue
        i += 1
    return found


def parse_spectrum_label(information_bytes):
    """Spectrum display name stored at the end of the Information stream."""
    if not information_bytes:
        return ""
    strings = _length_prefixed_strings(information_bytes)
    if strings:
        return strings[-1]
    ascii_runs = re.findall(rb"[\x20-\x7e]{2,}", information_bytes)
    if ascii_runs:
        return ascii_runs[-1].decode("ascii", "replace").strip()
    return ""


def parse_project_info(info_bytes):
    data = info_bytes or b""
    strings = [run.decode("ascii", "replace").strip() for run in re.findall(rb"[\x20-\x7e]{3,}", data)]
    strings = [text for text in strings if text]
    project_name = strings[0] if strings else ""
    instrument = ""
    for text in strings[1:]:
        if text:
            instrument = text
            break
    return project_name, instrument


def parse_spectrum_counts(spectrum_bytes):
    """XrayData/Spectrum: 10-byte header followed by little-endian uint32 counts."""
    if not spectrum_bytes or len(spectrum_bytes) < 14:
        raise ValueError("Spectrum stream is too short")
    n_channels = (len(spectrum_bytes) - 10) // 4
    if n_channels <= 0:
        raise ValueError("Spectrum stream has no channel data")
    counts = np.frombuffer(spectrum_bytes, dtype="<u4", offset=10, count=n_channels)
    return counts.astype(float)


def energy_axis_for_channels(n_channels, xgt2_bytes=None, processor_bytes=None):
    """Build the keV axis used by XGT EMSA exports.

    Existing XGT-7200 EMSA files from this lab use:
        energy_keV = -0.400 + channel * 0.010
    for 4096-channel spectra. Other channel counts keep the same offset and
    scale the channel width so the covered energy range stays similar.
    """
    offset_kev = -0.400
    if n_channels == 4096:
        ev_per_channel = 10.0
    elif n_channels == 2048:
        ev_per_channel = 20.0
    elif n_channels == 1024:
        ev_per_channel = 20.0
    else:
        ev_per_channel = 10.0 * (4096.0 / float(n_channels or 4096))

    channels = np.arange(n_channels, dtype=float)
    return offset_kev + channels * (ev_per_channel / 1000.0)


def _stream_map(ole):
    streams = {}
    for entry in ole.listdir(streams=True, storages=False):
        streams[tuple(entry)] = ole.openstream(entry).read()
    return streams


def _find_streams_ending_with(streams, suffix):
    suffix = tuple(part.lower() for part in suffix)
    matches = []
    for path, data in streams.items():
        lowered = tuple(part.lower() for part in path)
        if len(lowered) >= len(suffix) and lowered[-len(suffix) :] == suffix:
            matches.append((path, data))
    return matches


def read_ipj_project(path):
    """Read spectra and names from an INCA/XGT .ipj project."""
    _require_olefile()
    if not is_ipj_file(path):
        raise ValueError(f"Not an OLE/IPJ project file: {path}")

    ole = olefile.OleFileIO(path)
    try:
        streams = _stream_map(ole)
    finally:
        ole.close()

    project_name = os.path.splitext(os.path.basename(path))[0]
    instrument = ""
    for stream_path, data in streams.items():
        if stream_path and stream_path[-1].lower() == "iincaprojectinfo":
            parsed_name, parsed_instrument = parse_project_info(data)
            if parsed_name:
                project_name = parsed_name
            instrument = parsed_instrument
            break

    spectra = []
    spectrum_streams = _find_streams_ending_with(streams, ("XrayData", "Spectrum"))
    for stream_path, spectrum_bytes in spectrum_streams:
        parent = stream_path[:-2]
        info_bytes = streams.get(parent + ("Information",), b"")
        xgt2_bytes = streams.get(parent + ("XGT2Data", "XGT2Data"), b"")
        processor_bytes = streams.get(parent + ("XrayDetector", "XStreamProcessor"), b"")
        label = parse_spectrum_label(info_bytes) or stream_path[-3]
        counts = parse_spectrum_counts(spectrum_bytes)
        energy = energy_axis_for_channels(len(counts), xgt2_bytes, processor_bytes)
        spectra.append(
            {
                "name": label,
                "root_name": spectrum_root_name(label),
                "path": "/".join(stream_path),
                "x": energy,
                "y": counts,
                "n_channels": int(len(counts)),
                "is_sum": normalize_standard_name(label) in {
                    normalize_standard_name(name) for name in SUM_SPECTRUM_NAMES
                } or label.strip().lower() == "sum spectrum",
            }
        )

    spectra.sort(key=lambda item: (_natural_key(item["name"]), item["path"]))
    return {
        "path": os.path.abspath(path),
        "filename": os.path.basename(path),
        "project_name": project_name or os.path.splitext(os.path.basename(path))[0],
        "instrument": instrument,
        "spectra": spectra,
        "n_spectra": len(spectra),
    }


def _natural_key(text):
    parts = re.split(r"(\d+)", str(text))
    key = []
    for part in parts:
        if part.isdigit():
            key.append(int(part))
        else:
            key.append(part.lower())
    return key


def group_spectra_by_root(spectra, include_sum=False):
    """Group spectra by root name, preserving replicate order."""
    groups = OrderedDict()
    for spectrum in spectra:
        if spectrum.get("is_sum") and not include_sum:
            continue
        root = spectrum.get("root_name") or spectrum_root_name(spectrum.get("name", ""))
        groups.setdefault(root, []).append(spectrum)
    return groups


def _looks_like_element_symbol(value):
    text = str(value).strip()
    return bool(re.fullmatch(r"[A-Za-z]{1,2}", text))


def load_composition_csv(path):
    """Load a standards composition CSV with values in ppm.

    Supported layouts:
      1. Header row = standard names, first column = element symbols
      2. Header row = element symbols, first column = standard names
    """
    df = pd.read_csv(path)
    if df.empty or df.shape[1] < 2:
        raise ValueError("Composition CSV must have a header row and at least two columns.")

    df = df.copy()
    df.columns = [str(col).strip() for col in df.columns]
    first_col = df.columns[0]
    other_headers = list(df.columns[1:])

    first_col_values = [str(v).strip() for v in df[first_col].tolist() if str(v).strip() and str(v).lower() != "nan"]
    header_are_elements = sum(_looks_like_element_symbol(h) for h in other_headers) >= max(1, len(other_headers) // 2)
    first_col_are_elements = sum(_looks_like_element_symbol(v) for v in first_col_values) >= max(1, len(first_col_values) // 2)

    compositions = {}
    if first_col_are_elements and not header_are_elements:
        # Rows are elements, columns are standards.
        for standard_name in other_headers:
            compositions[standard_name] = {}
        for _, row in df.iterrows():
            element = str(row[first_col]).strip()
            if not _looks_like_element_symbol(element):
                continue
            element = element[0].upper() + element[1:].lower() if len(element) > 1 else element.upper()
            for standard_name in other_headers:
                value = row[standard_name]
                parsed = _parse_ppm(value)
                if parsed is not None:
                    compositions[standard_name][element] = parsed
    elif header_are_elements:
        # Rows are standards, columns are elements.
        for _, row in df.iterrows():
            standard_name = str(row[first_col]).strip()
            if not standard_name or standard_name.lower() == "nan":
                continue
            compositions[standard_name] = {}
            for element_header in other_headers:
                if not _looks_like_element_symbol(element_header):
                    continue
                element = element_header[0].upper() + element_header[1:].lower() if len(element_header) > 1 else element_header.upper()
                parsed = _parse_ppm(row[element_header])
                if parsed is not None:
                    compositions[standard_name][element] = parsed
    else:
        raise ValueError(
            "Could not interpret the composition CSV. "
            "Use a header row of standard names and a first column of element symbols, "
            "or a header row of element symbols and a first column of standard names."
        )

    compositions = {name: values for name, values in compositions.items() if values}
    if not compositions:
        raise ValueError("No numeric ppm values were found in the composition CSV.")
    return compositions


def _parse_ppm(value):
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return None
    text = str(value).strip()
    if not text or text.lower() in {"nan", "na", "n/a", "<dl", "bdl"}:
        return None
    text = text.replace(",", "")
    try:
        return float(text)
    except ValueError:
        return None


def apply_compositions_to_roots(root_names, compositions):
    """Match CSV standard names onto imported spectrum root names."""
    matched = {}
    unmatched_csv = []
    csv_names = list(compositions.keys())
    for csv_name in csv_names:
        root = match_standard_name(csv_name, root_names)
        if root is None:
            unmatched_csv.append(csv_name)
        else:
            matched[root] = compositions[csv_name]
    unmatched_roots = [root for root in root_names if root not in matched]
    return matched, unmatched_roots, unmatched_csv
