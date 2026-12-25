"""What the web UI's skill editor saved in its own test (data/FillingSkills-edited.json.gz, October), with today's names."""
import gzip
import json
from pathlib import Path
import re


def edited_skills() -> dict:
    """The filling module's Skills submodel with a new skill DoubleDose. Since the recording the AASs lost their suffix (21 Dec), the
    module's composite Dispensing became Filling (21 Dec) and the pump's primitive Dispense became Dispensing (25 Dec)."""
    text = gzip.decompress((Path(__file__).parent / "data" / "FillingSkills-edited.json.gz").read_bytes()).decode("utf-8")
    text = re.sub(r"(Filling(?:Module|LinearAxis|Pump|Scale))AAS", r"\1", text)
    text = re.sub(r"(?<![A-Za-z])Dispensing(?![a-z])", "Filling", text)
    return json.loads(re.sub(r"(?<![A-Za-z])Dispense(?![a-z])", "Dispensing", text))
