from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from unicodedata import normalize


RULE_VERSION = "demo-1"
REVIEWABLE_DOCUMENT_STATES = ("READY", "NEEDS_REVIEW")
ACTIVE_EVALUATION_STATES = ("QUEUED", "RUNNING")


def check_constraints(candidate, constraints):
    checks = []
    maximum = constraints.get("max_budget")
    if maximum is not None:
        compatible = candidate["tax_included"] == constraints["tax_included"]
        verdict = ("UNKNOWN" if not compatible else
                   "PASS" if Decimal(candidate["amount"]) <= Decimal(maximum) else "FAIL")
        checks.append({"code": "MAX_BUDGET", "verdict": verdict, "actual": candidate["amount"],
                       "limit": maximum, "reason": "TAX_BASIS_MISMATCH" if not compatible else None,
                       "tax_included": constraints["tax_included"]})
    maximum = constraints.get("max_delivery_days")
    if maximum is not None:
        actual = candidate["delivery_days"]
        checks.append({"code": "MAX_DELIVERY_DAYS", "verdict": "PASS" if actual <= maximum else "FAIL",
                       "actual": actual, "limit": maximum, "reason": None})
    return checks


def compare_technical(criterion, review):
    if not review or not review["evidence_ids"] or not (review.get("actual_value") or "").strip():
        return "UNKNOWN", "MISSING_MEASUREMENT_EVIDENCE"
    expected_unit = normalize("NFKC", criterion.get("unit") or "").strip()
    actual_unit = normalize("NFKC", review.get("actual_unit") or "").strip()
    if expected_unit != actual_unit:
        return "UNKNOWN", "UNIT_MISMATCH"
    text = normalize("NFKC", review["actual_value"]).strip()
    if criterion["operator"] == "EQUAL":
        expected = normalize("NFKC", criterion["value"]).strip()
        accepted = text == expected
    else:
        try:
            value = Decimal(text)
        except InvalidOperation:
            return "UNKNOWN", "INVALID_MEASUREMENT"
        if not value.is_finite():
            return "UNKNOWN", "INVALID_MEASUREMENT"
        lower, upper = criterion.get("minimum"), criterion.get("maximum")
        accepted = (lower is None or value >= Decimal(lower)) and (upper is None or value <= Decimal(upper))
    if not accepted:
        return "FAIL", "OUTSIDE_CRITERION"
    if review["verdict"] == "UNKNOWN":
        return "UNKNOWN", "REVIEW_PENDING"
    return review["verdict"], None


def evaluate_candidate(requirements: list[dict], candidate: dict, matching: dict, constraints=None):
    reviews = {item["requirement_item_id"]: item for item in candidate["reviews"]}
    findings = []
    qualifications = candidate.get('qualification_findings', [])
    constraint_findings = check_constraints(candidate, constraints or {})
    gates = qualifications + constraint_findings
    hard_fail = any(row["verdict"] == "FAIL" for row in gates)
    hard_unknown = any(row["verdict"] == "UNKNOWN" for row in gates)

    for requirement in requirements:
        review = reviews.get(requirement["id"])
        verdict = review["verdict"] if review else "UNKNOWN"
        reason = None
        if requirement.get("technical_criterion"):
            verdict, reason = compare_technical(requirement["technical_criterion"], review)
        if requirement["required"]:
            hard_fail |= verdict == "FAIL"
            hard_unknown |= verdict == "UNKNOWN"
        findings.append({
            "item_id": requirement["id"],
            "verdict": verdict,
            "criterion_reason": reason,
            "review": review,
            "suggested_evidence_ids": matching["suggestions"].get(requirement["id"], []),
        })

    eligibility = "INELIGIBLE" if hard_fail else "PENDING_REVIEW" if hard_unknown else "ELIGIBLE"
    return {
        "quotation_version_id": candidate["quotation_version_id"],
        "eligibility": eligibility,
        "matching": matching,
        "findings": findings,
        "qualification_findings": qualifications,
        "constraint_findings": constraint_findings,
    }


def normalized_cost(best: Decimal, value: Decimal) -> Decimal:
    return Decimal("100") if value == best else Decimal("100") * best / value


def rounded(value: Decimal) -> str:
    return str(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def score_candidates(snapshot: dict, evaluations: list[dict]):
    by_id = {row["quotation_version_id"]: row for row in evaluations}
    if len(by_id) != len(evaluations) or set(by_id) != {
        candidate["quotation_version_id"] for candidate in snapshot["candidates"]
    }:
        raise ValueError("Candidate results do not match snapshot")

    weights = snapshot["weights"]
    results = []
    comparable = []
    tie_breaker = snapshot.get("tie_breaker", "SHARED")
    for candidate in snapshot["candidates"]:
        evaluation = by_id[candidate["quotation_version_id"]]
        verdicts = [finding["verdict"] for finding in evaluation["findings"]]
        row = {**evaluation, "score": None, "rank": None, "components": {}}
        if row["eligibility"] != "ELIGIBLE":
            row["scoring_status"] = "BLOCKED"
        elif (weights["price"] or tie_breaker == "PRICE") and candidate["tax_included"] != snapshot["tax_included"]:
            row["scoring_status"] = "TAX_BASIS_MISMATCH"
        elif weights["technical"] and "UNKNOWN" in verdicts:
            row["scoring_status"] = "TECHNICAL_PENDING"
        else:
            row["scoring_status"] = "RANKED"
            comparable.append((row, candidate, verdicts))
        results.append(row)

    baselines = None
    if comparable:
        best_price = min(Decimal(candidate["amount"]) for _, candidate, _ in comparable)
        best_delivery = min(candidate["delivery_days"] for _, candidate, _ in comparable)
        baselines = {
            "price": str(best_price) if weights["price"] else None,
            "delivery": best_delivery if weights["delivery"] else None,
        }
        for row, candidate, verdicts in comparable:
            components = {}
            if weights["price"]:
                components["price"] = normalized_cost(best_price, Decimal(candidate["amount"]))
            if weights["delivery"]:
                components["delivery"] = normalized_cost(Decimal(best_delivery), Decimal(candidate["delivery_days"]))
            if weights["technical"]:
                components["technical"] = Decimal(100 * verdicts.count("PASS")) / len(verdicts)
            total = sum((value * weights[key] / 100 for key, value in components.items()), start=Decimal(0))
            row["score"] = rounded(total)
            row["components"] = {key: rounded(value) for key, value in components.items()}

        def ranking_key(entry):
            row, candidate, _ = entry
            secondary = 0
            if tie_breaker == "PRICE":
                secondary = Decimal(candidate["amount"])
            elif tie_breaker == "DELIVERY":
                secondary = candidate["delivery_days"]
            return -Decimal(row["score"]), secondary

        previous_key = None
        rank = 0
        for position, entry in enumerate(sorted(comparable, key=ranking_key), start=1):
            key = ranking_key(entry)
            if key != previous_key:
                rank = position
                previous_key = key
            entry[0]["rank"] = rank

    return {"candidates": results, "baselines": baselines}
