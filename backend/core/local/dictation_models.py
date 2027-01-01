"""Speech models for offline dictation in the desktop app.

The app downloads a TinyASR model the first time the user dictates in one of its
languages. The files come from one pinned revision, and each has a pinned size and
SHA-256. This download is the only network request of offline dictation.
"""

from __future__ import annotations

import gzip
import hashlib
import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from ..config import settings

logger = logging.getLogger(__name__)

_BASE_URL = "https://huggingface.co/TelegramMessenger/TinyASR/resolve/0b8ad96c026b90e3d47e20fa2b3d7b0c87a68239/models"
_TIMEOUT = httpx.Timeout(30.0)
_ATTEMPTS = 3
_CHUNK = 256 * 1024


class ModelDownloadError(Exception):
    """A model file could not be downloaded, or it is not the pinned file."""


class _CancelledError(Exception):
    """The user cancelled the download."""


@dataclass(frozen=True)
class ModelFile:
    """One pinned gzip file. ``size`` and ``sha256`` describe the compressed file."""

    name: str
    size: int
    sha256: str

    @property
    def path(self) -> Path:
        """The unpacked file on this computer. A new pin gets a new name."""
        return models_dir() / f"{self.sha256[:12]}-{self.name}"


def _models(table: str) -> dict[str, ModelFile]:
    """Read the pinned table into one entry per language.

    Args:
        table: Lines of languages, size and SHA-256. The languages make the file's name.

    Returns:
        Language code mapped to its model file.
    """
    models = {}
    for line in table.split("\n"):
        if line.strip():
            languages, size, sha256 = line.split()
            file = ModelFile(f"{languages}.tzf", int(size), sha256)
            models |= dict.fromkeys(languages.split("-"), file)
    return models


VOICE_DETECTOR = ModelFile(
    "silero_vad.onnx", 1936861, "4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13"
)
# A later line wins. English uses the model that the dictation comparison measured.
MODELS = _models("""
am 36730123 51a75b6df8bdc1b1d220015c5a9849499dfe63b8e1c59b7e9d4fa5777f6bb827
ar 31288180 ab77dcb6a17fd2b4b0d0ecf1534f6b1147ab28dbabcd6e5a4c4340bdd5eeb4e3
be 36771925 550c75a2e67f7d9a8f9a294a30d174ea3d4e6823035ce7905581f034c406f744
bg-sr-hr-bs-sl-mk 36792910 5a0818f88129b4ca15a6e5684901329a056661d9b8b8025d69ac8bb242d9d189
gu-bn-pa-si-or-as 38290793 5199fb8981ed019731d7baa1b078043607814b9c10ee76f0ef741a4583d9c83d
bn 35834382 acf676cdf33b97072f83224a5af7af105f1a4d86d7e448b6a4afc5d387cba791
el 35845004 d3f8672c1908d2bcc34c92ee33b32ea89deea0c0e94559b923d5b4a7f3cc2361
en-es-it-pt 32201841 7f2dcfcf16abd076769291aff538afa48ae08697c1ec69b90c7b9896f28b2e20
en-km 30127841 3c967ecf85208ef859f8610084df306b844f01a82f072aeda1413f960774d590
en-ru-uk 33400935 5215d4e6c90b9c119f1267862d83833ba5b6ea9c28c5df4ebefe4265e26f2f53
fa 35815690 88dce8f9af55e337f325834222808017fe5764a35e5a8ac52375b4779808e71f
fr-de 32274593 bad824503ae2250abab9004e36e863746e540209e01200a2294314e185a6b226
he 37799563 dcda824d137c690816796803af6dfccaab82beb3a1d9387e446803b12aa2d365
hi-mr-ur 31845582 e3e961db0dfb0fc7508b70015280a1e7aae97d5a458840ca08b7d475e59a94ed
hu-fi-et 37774766 1a9748a89206e1dd0d34111d36e9c26e6ce81118da9258287601adcaaebca353
id-ms 31307736 5f4dc3a9a59b4ffbac3dfcef3cbd487c1859cb3967f38c1400e7a85230ae7eac
ja 38764152 a45ae9ceefd835f445129186d305162ee40a2c7603b2c8bd762e4a51cbb303d7
ka-hy 36813389 28977ea8f4dae34968e1bc8f717dc8c34773fdbad97e5991c4fa369e22e5d73b
kk-ky 37766858 9af0bc3bb49824d7c5e02a9f81118b19d5d8984af75479a8ab18e8e0ccc7bd12
ko 37771646 90628502ceb88b0d06f7d47a0d01f2a2c5be7ff5df940050c8a58837396a24f0
ku 36787158 142e1985f19571e75761fecd7d40d27d67f6c21090e4245cdebbb28205b08ae8
lt-lv 36807639 908d833e27a77289c20ff114b9567e45836d33eb7b79af037df649906b7d6991
mn 36715471 4ad0c074a4996f2e7de27a96504b5967fb53dc218b1c701c7c7b34d87f50f295
my 35838550 d0deec7b8c745e5f66424c3b98e745d300b0c5f881372a040216dfcbdffda7ce
nl-sv-no-da-is-af 38278216 f3953e13b986071c11fc333ae6d9ca973fc0a67e9364fb5203e4ac7082e8d234
pl-cs-sk 31813763 66ecf9a7b787e9dc77e8b1eb56357e38f309101ea8c531825b34961f8da891fd
ro-sq 36809390 3ded1e7a2330cf38ebabbf1521d90f91ab6f3c32fbf01be009910fc190546d91
ta-te-kn-ml 38749394 650a602c38c3472f0edc7aed79419fa059dc1b8887dc2e49e2333503add04853
tg 36742394 362f72d70df36b7c7dfeb78b440165d2c3035468dcb39eed0997aa371ebe2f69
th-lo 36804870 0293cfe94a3a344c308365e348570427d6436f7bcc737da961d69eedc4c2b7d8
tk 36778359 17c8a03f92f6a80f3d20536fea81b685b8fe801f7b2226c767cf0f27fb27c967
tr-az 31313496 8c24de3262e4615cb0734a32be7ebf9e48eaddf60d9a9bfd4f95d16bb0691a78
tt-ba 37754681 3417ec872ce7cd9fff0935534a01d788d05b66d5c3e1b6c84f2b46d020442052
uz 34192838 28593eb4d94907077162a508c3953913e25ee1ae7e1c49888812e86e4a955546
vi 36794068 57435cb0ccc03aabd571b15fe550dcb5474f7abc75d4e7f541aaa7d5cf6d25fe
yue 39728127 8e7cce5aed5c546930259bb7f0eb5073b72194c2a403775b5b30e00c32fec29e
zh 37248428 533cd1ccf30fc6f4e0308dfa81f80f0323bacc51a927c1850a24e7a8e176bb59
""")


def models_dir() -> Path:
    """Return the folder that holds the downloaded models.

    Returns:
        A folder in the app's own data folder.
    """
    return Path(settings.local_state_dir) / "dictation-models"


def _digest_file(file: ModelFile) -> Path:
    """Return the path of the note with the unpacked file's SHA-256.

    Args:
        file: The model file.

    Returns:
        The path beside the unpacked file.
    """
    return file.path.with_name(f"{file.path.name}.sha256")


def is_ready(file: ModelFile) -> bool:
    """Tell whether the unpacked file is there and still has the content that the download verified.

    Args:
        file: The model file.

    Returns:
        False for a missing or changed file.
    """
    try:
        with file.path.open("rb") as model:
            return hashlib.file_digest(model, "sha256").hexdigest() == _digest_file(file).read_text(encoding="ascii")
    except (OSError, ValueError):
        return False


@dataclass
class _Download:
    """The download of one language's files, shared by every caller that asks for it."""

    files: list[ModelFile]
    done: int = 0
    running: bool = True
    failed: bool = False
    cancelled: bool = False
    ended: threading.Event = field(default_factory=threading.Event)

    @property
    def total(self) -> int:
        """The bytes of all files of this download."""
        return sum(file.size for file in self.files)

    def run(self, client: httpx.Client | None = None) -> None:
        """Fetch every file. The outcome is in ``failed``.

        Args:
            client: HTTP client to use instead of a new one.
        """
        try:
            models_dir().mkdir(mode=0o700, parents=True, exist_ok=True)
            with client or httpx.Client(timeout=_TIMEOUT, follow_redirects=True) as http:
                before = 0
                for file in self.files:
                    self._fetch(http, file, before)
                    before += file.size
        except _CancelledError:
            # The part file stays, so the next download continues after its bytes.
            logger.info("dictation model download cancelled")
        except (ModelDownloadError, httpx.HTTPError, OSError) as err:
            logger.warning("dictation model download failed: %s", err)
            self.failed = True
        finally:
            self.running = False
            self.ended.set()

    def run_after(self, others: list[_Download]) -> None:
        """Fetch every file when the cancelled downloads end: they can still write the same part files.

        Args:
            others: The cancelled downloads.
        """
        for other in others:
            other.ended.wait()
        self.run()

    def _fetch(self, http: httpx.Client, file: ModelFile, before: int) -> None:
        """Download one file, verify it and put it in place.

        Args:
            http: The HTTP client.
            file: The file.
            before: The bytes of the files that are already done.

        Raises:
            ModelDownloadError: The file is not the pinned one.
        """
        part = file.path.with_name(f"{file.path.name}.part")
        for attempt in range(1, _ATTEMPTS + 1):
            try:
                self._receive(http, file, part, before)
                break
            except httpx.HTTPError:
                # The next attempt continues after the bytes that arrived.
                if attempt == _ATTEMPTS:
                    raise
        with part.open("rb") as packed:
            digest = hashlib.file_digest(packed, "sha256").hexdigest()
        if digest != file.sha256:
            part.unlink()
            raise ModelDownloadError(f"{file.name} is not the pinned file")
        self._unpack(file, part)

    def _receive(self, http: httpx.Client, file: ModelFile, part: Path, before: int) -> None:
        """Append the missing bytes of one file to its part file.

        Args:
            http: The HTTP client.
            file: The file.
            part: The part file, which an earlier attempt can have started.
            before: The bytes of the files that are already done.

        Raises:
            ModelDownloadError: The server sends more than the pinned size, or leaves HTTPS.
            _CancelledError: The user cancelled.
        """
        if self.cancelled:
            raise _CancelledError
        have = part.stat().st_size if part.exists() else 0
        if have >= file.size:
            return
        # The hash is of the compressed file, so nothing on the way may unpack it.
        headers = {"Accept-Encoding": "identity"} | ({"Range": f"bytes={have}-"} if have else {})
        with http.stream("GET", f"{_BASE_URL}/{file.name}.gz", headers=headers) as answer:
            answer.raise_for_status()
            if answer.url.scheme != "https":
                raise ModelDownloadError(f"{file.name} was not served over HTTPS")
            if answer.status_code != httpx.codes.PARTIAL_CONTENT:
                have = 0
            with part.open("ab" if have else "wb") as out:
                for piece in answer.iter_raw(_CHUNK):
                    if self.cancelled:
                        raise _CancelledError
                    have += len(piece)
                    if have > file.size:
                        break
                    out.write(piece)
                    self.done = before + have
        if have > file.size:
            part.unlink()
            raise ModelDownloadError(f"{file.name} is larger than the pinned file")
        if have < file.size:
            raise httpx.RemoteProtocolError(f"{file.name} stopped at {have} of {file.size} bytes")

    def _unpack(self, file: ModelFile, part: Path) -> None:
        """Unpack a verified part file and move it into place in one step.

        Args:
            file: The file.
            part: The verified compressed file.
        """
        fresh = file.path.with_name(f"{file.path.name}.new")
        digest = hashlib.sha256()
        with gzip.open(part, "rb") as packed, fresh.open("wb") as out:
            while piece := packed.read(_CHUNK):
                digest.update(piece)
                out.write(piece)
        _digest_file(file).write_text(digest.hexdigest(), encoding="ascii")
        fresh.replace(file.path)
        part.unlink()


_lock = threading.Lock()
_downloads: dict[str, _Download] = {}


def language_files(language: str) -> list[ModelFile]:
    """Return the files that dictation in one language needs.

    Args:
        language: A language of ``MODELS``.

    Returns:
        The speech model and the voice detector.
    """
    return [VOICE_DETECTOR, MODELS[language]]


def status(language: str) -> dict[str, str | int]:
    """Tell whether one language can be dictated now.

    Args:
        language: A language of ``MODELS``.

    Returns:
        ``model`` is ``ready``, ``missing``, ``downloading`` or ``failed``, with the bytes that arrived and their total.
    """
    files = language_files(language)
    download = _downloads.get(MODELS[language].name)
    if download is not None and download.running:
        return {"model": "downloading", "done": download.done, "total": download.total}
    if all(is_ready(file) for file in files):
        return {"model": "ready", "done": 0, "total": 0}
    return {
        "model": "failed" if download is not None and download.failed else "missing",
        "done": 0,
        "total": sum(file.size for file in files),
    }


def start_download(language: str) -> None:
    """Start the download of one language in the background, unless it runs or is done.

    Args:
        language: A language of ``MODELS``.

    Raises:
        ModelDownloadError: The model of another language downloads now.
    """
    name = MODELS[language].name
    with _lock:
        running = _downloads.get(name)
        if running is not None and running.running and not running.cancelled:
            return
        files = [file for file in language_files(language) if not is_ready(file)]
        if not files:
            return
        # Two languages that start together would both write the voice detector's part file.
        others = [other for other in _downloads.values() if other.running]
        if not all(other.cancelled for other in others):
            raise ModelDownloadError("another model is downloading")
        download = _downloads[name] = _Download(files)
        threading.Thread(target=download.run_after, args=(others,), name="dictation-model", daemon=True).start()


def cancel_download(language: str) -> None:
    """Stop the download of one language, if it runs. It ends at the next piece that arrives.

    Args:
        language: A language of ``MODELS``.
    """
    download = _downloads.get(MODELS[language].name)
    if download is not None:
        download.cancelled = True


def remove(language: str) -> None:
    """Delete the speech model of one language. The voice detector stays: every language uses it.

    Args:
        language: A language of ``MODELS``.

    Raises:
        ModelDownloadError: The model downloads now.
    """
    file = MODELS[language]
    with _lock:
        download = _downloads.get(file.name)
        if download is not None and download.running:
            raise ModelDownloadError("the model is downloading")
        _downloads.pop(file.name, None)
        for path in (
            file.path,
            _digest_file(file),
            *(file.path.with_name(f"{file.path.name}.{end}") for end in ("part", "new")),
        ):
            path.unlink(missing_ok=True)
