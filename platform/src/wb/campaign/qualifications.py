"""Match an official dataset and exact reviewed inputs to retained Small evidence."""

from wb.compliance import FORMAT, previous_attempt, valid_suite
from wb.compliance_inputs import digest
from wb.runtime.entry import PROFILE, read_json
from wb.runtime.host import InvalidSetup
from wb.runtime.services import digest_file


def retained_pass(ledger, entry, allocation, dataset, expected=None):
    frozen = entry.freeze_reference()
    scope = entry.data["review"].get("scope", {})
    reviewed = scope.get("allocations", {}).get(allocation)
    if entry.data["review"]["status"] != "passed" or scope.get("profile") != PROFILE or not reviewed:
        raise InvalidSetup(f"{entry.id}/{allocation} needs an exact passed review before a campaign")
    matches = []
    for directory in sorted(ledger.glob("[0-9a-f]" * 64)):
        if (directory / "invalidation.json").exists():
            continue
        prior = previous_attempt(directory, None, None)
        if not prior:
            continue
        path, record = prior
        configuration = record["configuration"]
        if (record["verdict"] != "qualifying" or record["outcome"] != "passed" or record["formatVersion"] != FORMAT
                or configuration.get("frozen") != frozen
                or configuration["entry"] != entry.id or configuration["allocation"] != allocation
                or configuration["reviewedInputSha256"] != reviewed or record["configurationSha256"] != digest(configuration)
                or directory.name != record["configurationSha256"] or (expected is not None and configuration != expected)):
            continue
        suite_path = path.with_name("suite.json")
        suite = read_json(suite_path)
        provenance = record["provenance"]
        if digest_file(suite_path) != record["suiteSha256"] or not valid_suite(
            suite, 0, {"id": record["attempt"], "allocation": allocation}, configuration, provenance,
        ):
            continue
        selection_digest = None
        if record["officialDataset"] != dataset:
            for selection_path in sorted((directory / "selections").glob("*.json")):
                selection = read_json(selection_path)
                if (selection["formatVersion"] == FORMAT and selection["verdict"] == "qualifying"
                        and selection["configurationSha256"] == directory.name
                        and selection["reviewedInputSha256"] == reviewed and selection["officialDataset"] == dataset
                        and selection["smallPass"] == {"attempt": record["attempt"],
                                                        "qualificationSha256": digest_file(path),
                                                        "suiteSha256": record["suiteSha256"]}):
                    selection_digest = digest_file(selection_path)
                    break
            if selection_digest is None:
                continue
        matches.append({"attempt": record["attempt"], "configurationSha256": directory.name,
                        "reviewedInputSha256": reviewed, "entryRevision": scope["entryRevision"],
                        "qualificationSha256": digest_file(path), "suiteSha256": record["suiteSha256"],
                        "selectionSha256": selection_digest})
    if len(matches) != 1:
        raise InvalidSetup(f"{entry.id}/{allocation} needs one retained, current qualifying Small pass for this dataset")
    return matches[0]
