import argparse
import re
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit

from huggingface_hub import hf_hub_download


HF_DATASET_FILE = re.compile(
    r"/datasets/([^/]+(?:/[^/]+)?)/(?:blob|resolve)/([^/]+)/(.+)"
)


def load_hf_data(hf_filepath: str, load_outputpath: str | Path) -> Path:
    """Download a Hugging Face dataset file to the requested path."""
    url = urlsplit(hf_filepath)
    match = HF_DATASET_FILE.fullmatch(url.path)
    if url.scheme != "https" or url.netloc != "huggingface.co" or match is None:
        raise ValueError(
            "Use a Hugging Face dataset file URL containing /blob/ or /resolve/."
        )

    repo_id, revision, filename = map(unquote, match.groups())
    cached_file = hf_hub_download(
        repo_id=repo_id,
        repo_type="dataset",
        revision=revision,
        filename=filename,
    )

    output_path = Path(load_outputpath).expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with TemporaryDirectory(dir=output_path.parent) as temp_dir:
        staged_file = Path(temp_dir) / output_path.name
        copyfile(cached_file, staged_file)
        staged_file.replace(output_path)

    return output_path


def main() -> None:
    from dotenv import load_dotenv

    parser = argparse.ArgumentParser(
        description="Download a Hugging Face dataset file.")
    parser.add_argument("hf_filepath", help="Hugging Face dataset file URL.")
    
    parser.add_argument("load_outputpath",
                        help="Destination path including the filename.When called from local terminal, it loads to the local path. When called inside a modal function, it loads to the modal cache.")
    args = parser.parse_args()

    load_dotenv()
    output_path = load_hf_data(args.hf_filepath, args.load_outputpath)
    print(f"Saved to {output_path}")


if __name__ == "__main__":
    main()
