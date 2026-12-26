"""Download the published tokenizers of open-weight models and pack them for ``open_tokenizers``.

Run it from ``backend`` after a change of ``SOURCES``::

    python -m scripts.pack_open_tokenizers <download folder>

Each file is pinned to a commit and a SHA-256. A packed file is written only
when it rebuilds every published file that it replaces.
"""

from __future__ import annotations

import base64
import bz2
import hashlib
import json
import sys
import urllib.request
from pathlib import Path
from typing import Any

from core.service_gateway.agents.open_tokenizers import DATA_DIR, rebuild

# (packed vocabulary, repository, commit, file, SHA-256 of the file).
SOURCES: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "o200k",
        "openai/gpt-oss-120b",
        "b5c939de8f754692c1647ca79fbf85e8c1e70f8a",
        "tokenizer.json",
        "0614fe83cadab421296e664e1f48f4261fa8fef6e03e63bb75c20f38e37d07d3",
    ),
    (
        "o200k",
        "thinkingmachines/Inkling",
        "828496eeae4c243ff1a22f7f28ff83694f2f7bc9",
        "tokenizer.json",
        "9fb6333a7db8fe5da90728e741e4a3ee4ac2ae12c5dd4958cc6f31688787d3c2",
    ),
    (
        "inkling-2",
        "thinkingmachines/Inkling-2-Mini",
        "5703cc202c340ac1bfcaa761345d5fd4cfc1d21c",
        "tokenizer.json",
        "7f332727f9a3f093dd452a39cc978e6757627e5dad1b0673aa4e75174f236dd6",
    ),
    (
        "glm",
        "zai-org/GLM-5.3-Flash",
        "46a050bec13002ad29ee795c16e61cf4fa3c4a9c",
        "tokenizer.json",
        "19e773648cb4e65de8660ea6365e10acca112d42a854923df93db4a6f333a82d",
    ),
    (
        "glm",
        "zai-org/GLM-4.7",
        "602d01efcdd332c5238ca4bcede555defbe83eb7",
        "tokenizer.json",
        "9340665016419c825c4bdabbcc9acc43b7ca2c68ce142724afa829abb1be5efd",
    ),
    (
        "qwen3.5",
        "Qwen/Qwen3.6-35B-A3B",
        "345d467b117d1fd5eda9b879a5988de9ae5f47a7",
        "tokenizer.json",
        "5f9e4d4901a92b997e463c1f46055088b6cca5ca61a6522d1b9f64c4bb81cb42",
    ),
    (
        "qwen3.5",
        "Qwen/Qwen3.8-27B",
        "37561816e66b5b9153b1b64c10968c18c1e6f4a0",
        "tokenizer.json",
        "0997f410c57a1f4e53b09e4be8f4a172d90edd9564368fb0847030937229b9f3",
    ),
    (
        "qwen3.5",
        "Qwen/Qwen4-35B-A3B",
        "c93e56b88723044caa5fb44d752795e41f7a0cc8",
        "tiktoken.model",
        "0962a705e31bbe4a227efd28017240ad97378a5aeb16ea0fa0b818048dda7315",
    ),
    (
        "qwen3",
        "Qwen/Qwen3-32B",
        "9216db5781bf21249d130ec9da846c4624c16137",
        "tokenizer.json",
        "aeb13307a71acd8fe81861d94ad54ab689df773318809eed3cbe794b4492dae4",
    ),
    (
        "qwen3",
        "Qwen/Qwen3-Coder-Next",
        "a7fbcb5c0e12d62a448eaa0e260346bf5dcc0feb",
        "tokenizer.json",
        "19564a48c4f71a2a1b937cce34c737a1e662b171c5f5d7edf641a15cd896f07d",
    ),
    (
        "qwen3",
        "Qwen/Qwen3-VL-8B-Instruct",
        "0c351dd01ed87e9c1b53cbc748cba10e6187ff3b",
        "tokenizer.json",
        "a5d85b6dcc535e6b93115a9ef287e6132fdbf30270da6218194ba742261173c7",
    ),
    (
        "qwen3",
        "Qwen/Qwen2.5-Coder-32B-Instruct",
        "381fc969f78efac66bc87ff7ddeadb7e73c218a7",
        "tokenizer.json",
        "c0382117ea329cdf097041132f6d735924b697924d6f6fc3945713e96ce87539",
    ),
    (
        "qwen3",
        "XiaomiMiMo/MiMo-V2.6-Pro-RL",
        "c8cea722e6b03e0358b9e0ae3684b6d9c6fa01e8",
        "tokenizer.json",
        "ff15eb925890d6b71b5160de4b846fbd13178438ab463b38ecc953e8cd1dcb3e",
    ),
    (
        "qwen3",
        "reflection/Beam-1.0-501B-A23B",
        "26ffcbfd40e0167180348f80658bc36f33fe9b10",
        "tokenizer.json",
        "0327721d51d744a802ba638105e92adf603f1f9cd7ce7b3a3defc7c518c708c1",
    ),
    (
        "deepseek",
        "deepseek-ai/DeepSeek-V4.1-Flash",
        "314113f8a7dadb388215396ba5fbee2c610a04d6",
        "tokenizer.json",
        "c90dfa01249db1be4245780a052ede752e1361c612ac6d08e2bdada7d599476b",
    ),
    (
        "deepseek",
        "deepseek-ai/DeepSeek-V4-Pro",
        "b5968e9190ef611bbf34a7229255be88a0e937c1",
        "tokenizer.json",
        "8f9f37ca37fdc4f5fd36d5cf4d3b0e8392edb4e894fd10cc0d70b4957c8633cf",
    ),
    (
        "deepseek",
        "deepseek-ai/DeepSeek-V3.2",
        "a7e62ac04ecb2c0a54d736dc46601c5606cf10a6",
        "tokenizer.json",
        "cd050be35cae877f8f0aa847f45aa87e23835a56ca32b29b28545597852784e5",
    ),
    (
        "deepseek",
        "deepseek-ai/DeepSeek-V3.2-Exp",
        "194c67e12b1b0d6df0ef373ddcf215bc84027409",
        "tokenizer.json",
        "32b34a41212e92f62e859cbbea121ae705a1fabbf157d9acf22d134ecd8dcf70",
    ),
    (
        "deepseek",
        "deepseek-ai/DeepSeek-R1-0528",
        "4236a6af538feda4548eca9ab308586007567f52",
        "tokenizer.json",
        "ecb6f9fc369894346f0511f4074ca75cee5cd5f3b06d02f1ba35fcd39f8e121d",
    ),
    (
        "deepseek",
        "deepseek-ai/DeepSeek-V3-0324",
        "e9b33add76883f293d6bf61f6bd89b497e80e335",
        "tokenizer.json",
        "621ac2e32d0dba658404412318818aaa8ce8cda492e59830109d8da6b517fb41",
    ),
    (
        "deepseek",
        "stepfun-ai/Step-3.7-Flash",
        "5f6244077ac62e04eec3f320501ff8c2b293373a",
        "tokenizer.json",
        "b564c620eb77fa11d0926011c2202347d6cfc358d79724ee04ae7007e13636f0",
    ),
    (
        "deepseek",
        "PrimeIntellect/INTELLECT-4",
        "77108025f8f549cb7a31a0d344ad4ce10ad46812",
        "tokenizer.json",
        "d530214eb867f380ca0f76c1f2064439b4b1bd6e5056cbff1100fb4088b695ac",
    ),
    (
        "kimi",
        "moonshotai/Moonlight-16B-A3B-Instruct",
        "4e735b07a89f73647dfab71ab91b840f362ede5b",
        "tiktoken.model",
        "b6c497a7469b33ced9c38afb1ad6e47f03f5e5dc05f15930799210ec050c5103",
    ),
    (
        "minimax",
        "MiniMaxAI/MiniMax-M1-80k",
        "8d1494b1a260e22040d5b9b2eb332eb44500b34d",
        "tokenizer.json",
        "369f547b736fad84af7c5bd8523ab1414b7116b5d167d84a10cf37c45dc79348",
    ),
    (
        "mistral",
        "mistralai/Mistral-Small-4-119B-2603",
        "7ecb947bde3885a67436a956c76681660eb32456",
        "tokenizer.json",
        "2ba5b3330fd84d5376fcca797cfb3b42eee6241ce23e3271e6fb2a115a8751bd",
    ),
    (
        "mistral",
        "mistralai/Ministral-3-14B-Instruct-2512",
        "d5c22c88d8d86ab6a1eb7a0a804720a111810dee",
        "tokenizer.json",
        "99cf274236c60277fcfad861a5a1007518687ad06ba8938760f50b55ffa0b1ef",
    ),
    (
        "mistral",
        "mistralai/Mistral-Large-3-675B-Instruct-2512",
        "51330c9da67945183568346369a07be224e5e1b0",
        "tokenizer.json",
        "577575622324b2e099e2648be26bdeb5e5815ffe66d7004e9e3ddbf421db6bf1",
    ),
    (
        "mistral",
        "mistralai/Mistral-Small-3.1-24B-Instruct-2503",
        "6422280d08bb8453a133c022ef110d6fdef41559",
        "tokenizer.json",
        "b76085f9923309d873994d444989f7eb6ec074b06f25b58f1e8d7b7741070949",
    ),
    (
        "mistral",
        "mistralai/Mistral-Small-3.2-24B-Instruct-2506",
        "95a6d26c4bfb886c58daf9d3f7332c857cb27b43",
        "tekken.json",
        "6e2501687ccd0e1f30f36319eaf2b46958b897811e246cd8eb5d385b9e3de7d1",
    ),
    (
        "mistral",
        "mistralai/Voxtral-Small-24B-2507",
        "da5b42409f279fdd92febee0511a6c32828569c1",
        "tekken.json",
        "4aaf3836c2a5332f029ce85a7a62255c966f47b6797ef81dedd0ade9c862e4a8",
    ),
    (
        "mistral",
        "mistralai/Mistral-Nemo-Instruct-2407",
        "04d8a90549d23fc6bd7f642064003592df51e9b3",
        "tokenizer.json",
        "e11c71726323d33da7b8d6f6f269f1988931c0a52b7122bcdd8c05042974e0db",
    ),
    (
        "mistral",
        "nvidia/NVIDIA-Nemotron-3-Ultra-550B-A55B-BF16",
        "77df655d5e9f8362164ed14dd8b48f8bce657498",
        "tokenizer.json",
        "623c34567aebb18582765289fbe23d901c62704d6518d71866e0e58db892b5b7",
    ),
    (
        "mistral",
        "nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-BF16",
        "fb0ee0bc6b3f70342afd8d84cb80dbadbaa8a1fe",
        "tokenizer.json",
        "d0432ad8b1c2984a2e2dca82e1933e3fd5628df6e95c51fba4c3ee9950dce299",
    ),
    (
        "muse",
        "meta-models/Muse-Glimmer-1.5-30B",
        "4bc2b4050e6e7ea0d989131dbe55d7eb5b1a72aa",
        "tokenizer.json",
        "c9dbee66967b58f31a7c27f723c3760da3526ccd0427578e8905b0abb0031c4d",
    ),
    (
        "command-a-plus",
        "CohereLabs/command-a-plus-05-2026-bf16",
        "5fb6fde5fd12ff89356aae552e11883bc49f069b",
        "tokenizer.json",
        "14bd1c49d7d11874921d324986713df4be21cd06060530c497dacef99919b7a5",
    ),
    (
        "ling",
        "inclusionAI/Ling-3.2-air",
        "3916830cb103f417b20d31ee4bec501627ea5385",
        "tokenizer.json",
        "e4089d45b9ad65634649f4d15733bd7c50cff78b8e2b42dbc150f2d60bebe050",
    ),
    (
        "ling",
        "inclusionAI/Ling-3.1-flash",
        "c252f7838ab7192c982ec503f3a32b32bad0bd1f",
        "tokenizer.json",
        "40fb9d7d7795b8bd305aeff39ce9963f3f450915b9553f2938e009be9a1fed60",
    ),
    (
        "ling",
        "inclusionAI/LingSante-3.1-air-VL",
        "1f398c937d6069994a156689636832c47d8c09be",
        "tokenizer.json",
        "fb7864e20c56d0b76b9de42a845b2f072b33739552c180e9d6180860610904db",
    ),
    (
        "cl100k",
        "ibm-granite/granite-4.2-8b",
        "a7042144125ce5ae64f89610e8289647fc000b9a",
        "tokenizer.json",
        "883975314d58743726347caaf2c32ac89afd5ad57222cffbc4f052f2ab27b2d7",
    ),
    (
        "cl100k",
        "microsoft/phi-4",
        "2db69c1c3e91a05d2c64a3185acfbaf36f744e25",
        "tokenizer.json",
        "9f38d05d9d25756bb2f181ab5a0cebcd59e638df10336fc7ed1010f7296d0298",
    ),
    (
        "ernie",
        "baidu/ERNIE-5.5-Flash-Preview",
        "32b76b6af10728554292bfc0f53e5dbb827109b4",
        "tokenizer.json",
        "20e7c81f36fdfb90db664583fc6426d5c2ac6d6bcaf631c910941a8d8f30f2d9",
    ),
    (
        "motif",
        "Motif-Technologies/Motif-3",
        "2ed2ed5cfabffa10fdabb2fc0d0288f8e6de893a",
        "tokenizer.json",
        "956d8a693e0ede5283c803aba3fe1d4b46b202d9faac007f947c6f5b61ce7864",
    ),
)

# How the repository's own Python code cuts a text into words. A ``tiktoken.model`` file holds only the vocabulary.
_WORDS = {
    # tokenization_moonshot.py
    "moonshotai/Moonlight-16B-A3B-Instruct": "|".join(
        (
            r"[\p{Han}]+",
            r"[^\r\n\p{L}\p{N}]?[\p{Lu}\p{Lt}\p{Lm}\p{Lo}\p{M}&&[^\p{Han}]]*[\p{Ll}\p{Lm}\p{Lo}\p{M}&&[^\p{Han}]]+(?i:'s|'t|'re|'ve|'m|'ll|'d)?",
            r"[^\r\n\p{L}\p{N}]?[\p{Lu}\p{Lt}\p{Lm}\p{Lo}\p{M}&&[^\p{Han}]]+[\p{Ll}\p{Lm}\p{Lo}\p{M}&&[^\p{Han}]]*(?i:'s|'t|'re|'ve|'m|'ll|'d)?",
            r"\p{N}{1,3}",
            r" ?[^\s\p{L}\p{N}]+[\r\n]*",
            r"\s*[\r\n]+",
            r"\s+(?!\S)",
            r"\s+",
        )
    ),
    # The tokenizer code of the Qwen4 repository
    "Qwen/Qwen4-35B-A3B": "|".join(
        (
            r"(?i:'s|'t|'re|'ve|'m|'ll|'d)",
            r"[^\r\n\p{L}\p{N}]?[\p{L}\p{M}]+",
            r"\p{N}",
            r" ?[^\s\p{L}\p{M}\p{N}]+[\r\n]*",
            r"\s*[\r\n]+",
            r"\s+(?!\S)",
            r"\s+",
        )
    ),
}


def _byte_letters() -> dict[int, str]:
    """Give each byte the letter that ``tokenizer.json`` files write for it.

    Returns:
        The letter of each byte.
    """
    visible = [*range(33, 127), *range(161, 173), *range(174, 256)]
    hidden = [byte for byte in range(256) if byte not in visible]
    return {byte: chr(byte) for byte in visible} | {byte: chr(256 + index) for index, byte in enumerate(hidden)}


def _from_ranks(tokens: list[bytes], words: str, first_id: int) -> dict[str, Any]:
    """Write a rank-based tokenizer in the ``tokenizer.json`` form, with no control tokens.

    Args:
        tokens: The tokens in the order of their ranks.
        words: The pattern that cuts a text into words.
        first_id: The id of the first token.

    Returns:
        The content, with no merges.
    """
    letters = _byte_letters()
    names = ("".join(letters[byte] for byte in token) for token in tokens)
    split = {"type": "Split", "pattern": {"Regex": words}, "behavior": "Isolated", "invert": False}
    to_bytes = {"type": "ByteLevel", "add_prefix_space": False, "trim_offsets": True, "use_regex": False}
    return {
        "version": "1.0",
        "added_tokens": [],
        "pre_tokenizer": {"type": "Sequence", "pretokenizers": [split, to_bytes]},
        "model": {"type": "BPE", "vocab": {name: first_id + rank for rank, name in enumerate(names)}},
    }


def _read(repo: str, name: str, data: bytes) -> dict[str, Any]:
    """Read a published file as ``tokenizer.json`` content.

    Args:
        repo: The source repository.
        name: The file name.
        data: The file.

    Returns:
        The content, with each merge as a pair of tokens. A rank-based file gives no merges.
    """
    if name == "tiktoken.model":
        ranks = {base64.b64decode(token): int(rank) for token, rank in map(bytes.split, data.splitlines())}
        return _from_ranks(sorted(ranks, key=ranks.__getitem__), _WORDS[repo], 0)
    content = json.loads(data)
    if name == "tekken.json":
        config = content["config"]
        first_id = config["default_num_special_tokens"]
        # The file lists more tokens than the model has. Mistral's own code drops the rest.
        tokens = [base64.b64decode(item["token_bytes"]) for item in sorted(content["vocab"], key=lambda t: t["rank"])]
        return _from_ranks(tokens[: config["default_vocab_size"] - first_id], config["pattern"], first_id)
    model = content["model"]
    model["merges"] = [merge.split(" ") if isinstance(merge, str) else merge for merge in model["merges"]]
    return content


def _fetch(folder: Path, repo: str, commit: str, name: str, sha256: str) -> bytes:
    """Get a pinned file, from the folder or from Hugging Face.

    Args:
        folder: The download folder.
        repo: The repository.
        commit: The commit.
        name: The file name.
        sha256: The expected SHA-256.

    Returns:
        The file.

    Raises:
        SystemExit: If the file has another hash.
    """
    path = folder / sha256
    if not path.exists():
        with urllib.request.urlopen(f"https://huggingface.co/{repo}/resolve/{commit}/{name}", timeout=300) as response:
            path.write_bytes(response.read())
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != sha256:
        raise SystemExit(f"{repo}/{name} does not match its SHA-256")
    return data


def _pack(contents: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Pack the tokenizers that share one vocabulary.

    Args:
        contents: The ``tokenizer.json`` content of each repository.

    Returns:
        The packed form.

    Raises:
        SystemExit: If the packed form does not rebuild a content.
    """
    packed: dict[str, Any] = {"tokens": "", "left_lengths": "", "tokenizers": {}}
    tokens: list[str] = []
    for repo, content in contents.items():
        model = content["model"]
        control = {token["content"] for token in content["added_tokens"]}
        own = sorted(model["vocab"].keys() - control, key=model["vocab"].__getitem__)
        tokens = max(tokens, own, key=len)
        merges = model.get("merges", [])
        one_merge_per_token = 0 < len(merges) == len({left + right for left, right in merges})
        if one_merge_per_token:
            left_of = {left + right: left for left, right in merges}
            packed["left_lengths"] = "".join(chr(ord("0") + len(left_of.get(token, ""))) for token in own)
        control_ids = {token: number for token, number in model["vocab"].items() if token in control}
        packed["tokenizers"][repo] = {
            "size": len(own),
            "first_id": model["vocab"][own[0]],
            "one_merge_per_token": one_merge_per_token,
            "rest": content | {"model": model | {"vocab": control_ids, "merges": []}},
        }
    packed["tokens"] = "\n".join(tokens)
    for repo, content in contents.items():
        rebuilt = rebuild(packed, repo)
        # A rank-based file has no merge list to compare: its rule is the one that ``rebuild`` applies.
        merges = content["model"].get("merges", rebuilt["model"]["merges"])
        if rebuilt != content | {"model": content["model"] | {"merges": merges}}:
            raise SystemExit(f"The packed form of {repo} differs from the published file")
    return packed


def main() -> None:
    """Download, pack and check every vocabulary."""
    folder = Path(sys.argv[1])
    folder.mkdir(parents=True, exist_ok=True)
    for vocabulary in dict.fromkeys(source[0] for source in SOURCES):
        contents = {
            repo: _read(repo, name, _fetch(folder, repo, commit, name, sha256))
            for group, repo, commit, name, sha256 in SOURCES
            if group == vocabulary
        }
        data = bz2.compress(json.dumps(_pack(contents), ensure_ascii=False).encode())
        (DATA_DIR / f"{vocabulary}.json.bz2").write_bytes(data)
        print(f"{vocabulary}: {len(contents)} tokenizers, {len(data):,} bytes")


if __name__ == "__main__":
    main()
