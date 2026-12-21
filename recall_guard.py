# { "Depends": "py-genlayer:1jb45aa8ynh2a9c9xn3b7qqh8sm5q93hwfp7jqmwsfhh8jpz09h6" }

import json
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from genlayer import *


@allow_storage
@dataclass
class RecallRecord:
    registrant: str
    product: str
    model_code: str          # normalized: uppercase alphanumerics and "-"
    authority_url: str       # regulator / safety-authority source
    manufacturer_url: str    # manufacturer source (different host)
    status: str              # REGISTERED / CONFIRMED / ACTIVE_UNMATCHED /
                             # NO_RECALL / CONFLICTED / CLOSED
    hazard: str              # fire / burn / choking / electrical /
                             # chemical / injury / other / unknown
    remedy: str              # replacement / refund / repair /
                             # stop_use / other / unknown
    model_in_authority: str      # YES / NO (deterministic containment)
    model_in_manufacturer: str   # YES / NO (deterministic containment)
    registered_at: u256
    verified_at: u256        # 0 until first verification round
    last_checked_at: u256    # 0 until first verification round
    check_count: u256        # verification + re-verification rounds


@allow_storage
@dataclass
class RecallCheck:
    recall_id: str
    checker: str
    kind: str                # VERIFY / REVERIFY
    authority_active: str    # yes / no / unknown (consensus reading)
    manufacturer_active: str  # yes / no / unknown (consensus reading)
    model_in_authority: str      # YES / NO (deterministic containment)
    model_in_manufacturer: str   # YES / NO (deterministic containment)
    hazard: str              # hazard enum (consensus reading)
    remedy: str              # remedy enum (consensus reading)
    result: str              # status after this round
    checked_at: u256


class RecallGuard(gl.Contract):
    """
    RecallGuard — two-source product recall verification with a
    deterministic model-containment proof and a re-verification
    lifecycle that can close a recall.

    WHY THIS EXISTS. "Is this exact model under an active recall?"
    is a safety question buyers, resellers and marketplaces answer
    by eyeballing two web pages: the regulator's recall notice and
    the manufacturer's own recall page. Either page alone is weak
    evidence — a manufacturer page can quietly drop a model, and a
    regulator notice can name a product family without covering
    the specific model in hand. RecallGuard binds the answer to a
    specific model code, checks BOTH independent sources by
    validator consensus, and keeps the record honest over time:
    recalls end, and this contract can say so.

    THE MECHANISM — two independent sources, two kinds of fact:

      1. REGISTER. Anyone registers (product, model_code,
         authority_url, manufacturer_url). The model code is
         normalized in code (uppercase alphanumerics and "-"), and
         the two URLs must be on DIFFERENT hosts — enforced
         deterministically before anything is stored, so the
         "two sources" can never be one site wearing two hats.
         The record starts REGISTERED.
      2. VERIFY, ONE CONSENSUS ROUND. Validators render both
         pages (6,000 chars each). Fact one is DETERMINISTIC and
         computed in contract code on each validator's own render:
         does the normalized model code (lowercase alphanumerics
         only) literally appear in the normalized page text
         (alphanumerics only)? Case, dashes and punctuation cannot
         hide or fake a model code. Fact two is a consensus
         reading: one LLM extraction over both pages returning
         ENUMS ONLY — whether each source states an active recall
         (yes/no/unknown), the hazard class and the remedy class.
         No free text enters the strict-equivalence payload, so
         validators must agree on every field exactly.
      3. DETERMINISTIC VERDICT. The status is decided by code, not
         by the model: both sources active AND the model code
         contained in both pages -> CONFIRMED. Both active but the
         model missing from either page -> ACTIVE_UNMATCHED (a
         recall exists, but this model is not proven covered).
         Both sources say no active recall -> NO_RECALL. Any
         disagreement or unknown -> CONFLICTED, stored as such
         rather than guessed away.
      4. RE-VERIFICATION LIFECYCLE. A CONFIRMED or
         ACTIVE_UNMATCHED recall can be re-checked by anyone with
         the same round. If both sources now say the recall is no
         longer active, the record flips to CLOSED. If both still
         say active and the model is contained in both, it stays
         (or becomes) CONFIRMED with a refreshed last_checked_at.
         Anything else keeps the current status while updating the
         stored flags, hazard and remedy. Every round — verify or
         reverify — is appended to a public per-recall check log.

    HOW THIS DIFFERS FROM OUR EARLIER CONTRACTS. FactAnchor
    snapshots page facts; CrossCheck corroborates a claim across
    two pages; QuoteAttest proves a quotation exists; EventVerify
    resolves event outcomes; PriceGuard computes a price
    deviation; GrantGate scores a milestone rubric; SiteClaim
    binds a wallet to a host via a challenge token. RecallGuard's
    subject is whether a SPECIFIC PRODUCT MODEL is under an
    ACTIVE recall: its proof is deterministic model-code
    containment inside both rendered sources, its guard is that
    the authority and manufacturer sources must be independent
    hosts, and its lifecycle admits the recall ending — CONFIRMED
    can become CLOSED. No earlier contract tracks a safety state
    that opens and closes over time.
    """

    recalls: TreeMap[str, RecallRecord]
    recall_ids: DynArray[str]
    recall_count: u256
    checks: TreeMap[str, RecallCheck]
    check_count_total: u256
    check_index_lists: TreeMap[str, str]

    # Render window per source page, in characters.
    RENDER_WINDOW = 6000

    def __init__(self):
        self.recall_count = u256(0)
        self.check_count_total = u256(0)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _now(self) -> int:
        try:
            raw = gl.message_raw.get("datetime")
            if raw:
                dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return int(dt.timestamp())
        except Exception:
            pass
        return int(time.time())

    def _validate_url(self, url: str) -> str:
        cleaned = url.strip()
        if not (cleaned.startswith("https://") or cleaned.startswith("http://")):
            raise Exception("URL must start with http:// or https://")
        if len(cleaned) > 512:
            raise Exception("URL must be at most 512 characters")
        return cleaned

    def _host_of(self, url: str) -> str:
        # Deterministic host extraction: scheme://host[:port]/...
        rest = url.split("://", 1)[1] if "://" in url else url
        host = rest.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
        host = host.split("@")[-1].split(":")[0].strip().lower()
        if host.startswith("www."):
            host = host[4:]
        return host

    def _normalize(self, text: str) -> str:
        # Deterministic normalization for the containment proof:
        # lowercase alphanumerics only — every other character
        # (dashes, spaces, punctuation) is dropped, so "AB-123",
        # "ab 123" and "AB123" all reduce to the same key.
        out = []
        for ch in str(text).lower():
            if ch.isalnum():
                out.append(ch)
        return "".join(out)

    def _normalize_model_code(self, model_code: str) -> str:
        # Storage form: uppercase alphanumerics and single "-"
        # separators, no leading/trailing dash.
        out = []
        last_dash = True
        for ch in str(model_code).strip().upper():
            if ch.isalnum():
                out.append(ch)
                last_dash = False
            elif ch == "-" and not last_dash:
                out.append("-")
                last_dash = True
        return "".join(out).strip("-")

    def _canon_active(self, value) -> str:
        v = str(value).strip().lower()
        if v not in ("yes", "no", "unknown"):
            return "unknown"
        return v

    def _canon_hazard(self, value) -> str:
        v = str(value).strip().lower()
        if v not in (
            "fire", "burn", "choking", "electrical",
            "chemical", "injury", "other", "unknown",
        ):
            return "unknown"
        return v

    def _canon_remedy(self, value) -> str:
        v = str(value).strip().lower()
        if v not in (
            "replacement", "refund", "repair",
            "stop_use", "other", "unknown",
        ):
            return "unknown"
        return v

    def _run_check(self, recall: RecallRecord) -> dict:
        # One consensus round over both sources. The model-code
        # containment test is deterministic on each validator's own
        # render; the active/hazard/remedy reading is the LLM's,
        # enums only. Validators must agree on every field exactly
        # under strict equivalence — no free text in the payload.
        product = recall.product
        model_code = recall.model_code
        model_key = self._normalize(model_code)
        authority_url = recall.authority_url
        manufacturer_url = recall.manufacturer_url

        def run_check() -> str:
            authority_page = str(
                gl.nondet.web.render(authority_url, mode="text")
            )[:6000]
            manufacturer_page = str(
                gl.nondet.web.render(manufacturer_url, mode="text")
            )[:6000]
            model_in_authority = (
                bool(model_key)
                and model_key in self._normalize(authority_page)
            )
            model_in_manufacturer = (
                bool(model_key)
                and model_key in self._normalize(manufacturer_page)
            )
            task = f"""
You are checking whether a specific product model is under an
ACTIVE product recall, using two sources: a safety authority /
regulator page and the manufacturer's page. Use ONLY the page
content below; never guess and never rely on prior knowledge.

Product: {product}
Model code: {model_code}

Authority page content:
{authority_page}

Manufacturer page content:
{manufacturer_page}

For each source decide whether it states that this product / model
is under an active, current recall. Answer "yes" only if the page
states an ongoing recall covering this product or model. Answer
"no" if the page states there is no recall, the recall is closed,
completed or expired, or the product is explicitly not recalled.
Answer "unknown" if the page has too little relevant content to
judge. Also classify the hazard and the remedy the recall offers;
use "unknown" when the pages do not say.

Respond in JSON:
{{
    "authority_active": str,    // exactly one of: "yes", "no", "unknown"
    "manufacturer_active": str, // exactly one of: "yes", "no", "unknown"
    "hazard": str, // exactly one of: "fire", "burn", "choking",
                   // "electrical", "chemical", "injury", "other",
                   // "unknown"
    "remedy": str  // exactly one of: "replacement", "refund",
                   // "repair", "stop_use", "other", "unknown"
}}
It is mandatory that you respond only using the JSON format above,
nothing else. Your output must be only JSON without any formatting
prefix or suffix, perfectly parsable by a JSON parser.
            """
            result = gl.nondet.exec_prompt(task).replace("```json", "").replace("```", "")
            parsed = json.loads(result)
            return json.dumps(
                {
                    "authority_active": self._canon_active(
                        parsed.get("authority_active", "unknown")
                    ),
                    "manufacturer_active": self._canon_active(
                        parsed.get("manufacturer_active", "unknown")
                    ),
                    "hazard": self._canon_hazard(
                        parsed.get("hazard", "unknown")
                    ),
                    "remedy": self._canon_remedy(
                        parsed.get("remedy", "unknown")
                    ),
                    "model_in_authority": (
                        "YES" if model_in_authority else "NO"
                    ),
                    "model_in_manufacturer": (
                        "YES" if model_in_manufacturer else "NO"
                    ),
                },
                sort_keys=True,
            )

        checked = json.loads(gl.eq_principle.strict_eq(run_check))
        return {
            "authority_active": self._canon_active(
                checked.get("authority_active", "unknown")
            ),
            "manufacturer_active": self._canon_active(
                checked.get("manufacturer_active", "unknown")
            ),
            "hazard": self._canon_hazard(checked.get("hazard", "unknown")),
            "remedy": self._canon_remedy(checked.get("remedy", "unknown")),
            "model_in_authority": (
                "YES"
                if str(checked.get("model_in_authority", "NO")).strip().upper() == "YES"
                else "NO"
            ),
            "model_in_manufacturer": (
                "YES"
                if str(checked.get("model_in_manufacturer", "NO")).strip().upper() == "YES"
                else "NO"
            ),
        }

    def _record_check(self, recall_id, kind, check, result):
        index = str(int(self.check_count_total))
        self.checks[index] = RecallCheck(
            recall_id=recall_id,
            checker=str(gl.message.sender_address),
            kind=kind,
            authority_active=check["authority_active"],
            manufacturer_active=check["manufacturer_active"],
            model_in_authority=check["model_in_authority"],
            model_in_manufacturer=check["model_in_manufacturer"],
            hazard=check["hazard"],
            remedy=check["remedy"],
            result=result,
            checked_at=u256(self._now()),
        )
        self.check_count_total = u256(int(self.check_count_total) + 1)
        if recall_id in self.check_index_lists and self.check_index_lists[recall_id]:
            self.check_index_lists[recall_id] = (
                self.check_index_lists[recall_id] + "," + index
            )
        else:
            self.check_index_lists[recall_id] = index

    def _apply_check(self, recall: RecallRecord, check: dict) -> None:
        recall.hazard = check["hazard"]
        recall.remedy = check["remedy"]
        recall.model_in_authority = check["model_in_authority"]
        recall.model_in_manufacturer = check["model_in_manufacturer"]
        recall.last_checked_at = u256(self._now())
        recall.check_count = u256(int(recall.check_count) + 1)

    # ------------------------------------------------------------------
    # Public write methods — the state machine
    # ------------------------------------------------------------------

    @gl.public.write
    def register_recall(
        self,
        product: str,
        model_code: str,
        authority_url: str,
        manufacturer_url: str,
    ) -> None:
        clean_product = product.strip()
        if len(clean_product) < 2 or len(clean_product) > 120:
            raise Exception("Product must be 2..120 characters")
        clean_model = self._normalize_model_code(model_code)
        if len(clean_model) < 2 or len(clean_model) > 40:
            raise Exception("Model code must be 2..40 characters after normalization")
        clean_authority = self._validate_url(authority_url)
        clean_manufacturer = self._validate_url(manufacturer_url)
        if self._host_of(clean_authority) == self._host_of(clean_manufacturer):
            raise Exception(
                "Authority and manufacturer URLs must be on different hosts"
            )
        recall_id = str(int(self.recall_count))
        self.recall_count = u256(int(self.recall_count) + 1)
        self.recalls[recall_id] = RecallRecord(
            registrant=str(gl.message.sender_address),
            product=clean_product,
            model_code=clean_model,
            authority_url=clean_authority,
            manufacturer_url=clean_manufacturer,
            status="REGISTERED",
            hazard="unknown",
            remedy="unknown",
            model_in_authority="NO",
            model_in_manufacturer="NO",
            registered_at=u256(self._now()),
            verified_at=u256(0),
            last_checked_at=u256(0),
            check_count=u256(0),
        )
        self.recall_ids.append(recall_id)

    @gl.public.write
    def verify_recall(self, recall_id: str) -> None:
        clean_id = recall_id.strip()
        if clean_id not in self.recalls:
            raise Exception("Recall not found")
        recall = self.recalls[clean_id]
        if recall.status != "REGISTERED":
            raise Exception("Only a REGISTERED recall can be verified")
        check = self._run_check(recall)
        self._apply_check(recall, check)
        recall.verified_at = u256(self._now())
        both_active = (
            check["authority_active"] == "yes"
            and check["manufacturer_active"] == "yes"
        )
        both_inactive = (
            check["authority_active"] == "no"
            and check["manufacturer_active"] == "no"
        )
        model_in_both = (
            check["model_in_authority"] == "YES"
            and check["model_in_manufacturer"] == "YES"
        )
        if both_active and model_in_both:
            recall.status = "CONFIRMED"
        elif both_active:
            recall.status = "ACTIVE_UNMATCHED"
        elif both_inactive:
            recall.status = "NO_RECALL"
        else:
            recall.status = "CONFLICTED"
        self.recalls[clean_id] = recall
        self._record_check(clean_id, "VERIFY", check, recall.status)

    @gl.public.write
    def reverify_recall(self, recall_id: str) -> None:
        clean_id = recall_id.strip()
        if clean_id not in self.recalls:
            raise Exception("Recall not found")
        recall = self.recalls[clean_id]
        if recall.status not in ("CONFIRMED", "ACTIVE_UNMATCHED"):
            raise Exception(
                "Only a CONFIRMED or ACTIVE_UNMATCHED recall can be re-verified"
            )
        check = self._run_check(recall)
        self._apply_check(recall, check)
        both_active = (
            check["authority_active"] == "yes"
            and check["manufacturer_active"] == "yes"
        )
        both_inactive = (
            check["authority_active"] == "no"
            and check["manufacturer_active"] == "no"
        )
        model_in_both = (
            check["model_in_authority"] == "YES"
            and check["model_in_manufacturer"] == "YES"
        )
        if both_inactive:
            recall.status = "CLOSED"
        elif both_active and model_in_both:
            recall.status = "CONFIRMED"
        # Otherwise the status is kept; flags, hazard and remedy
        # were already refreshed by _apply_check.
        self.recalls[clean_id] = recall
        self._record_check(clean_id, "REVERIFY", check, recall.status)

    # ------------------------------------------------------------------
    # Public view methods
    # ------------------------------------------------------------------

    def _recall_dict(self, recall_id: str, r: RecallRecord) -> dict:
        return {
            "recall_id": recall_id,
            "registrant": r.registrant,
            "product": r.product,
            "model_code": r.model_code,
            "authority_url": r.authority_url,
            "manufacturer_url": r.manufacturer_url,
            "status": r.status,
            "hazard": r.hazard,
            "remedy": r.remedy,
            "model_in_authority": r.model_in_authority,
            "model_in_manufacturer": r.model_in_manufacturer,
            "registered_at": int(r.registered_at),
            "verified_at": int(r.verified_at),
            "last_checked_at": int(r.last_checked_at),
            "check_count": int(r.check_count),
        }

    @gl.public.view
    def get_recall(self, recall_id: str) -> dict:
        if recall_id not in self.recalls:
            raise Exception("Recall not found")
        return self._recall_dict(recall_id, self.recalls[recall_id])

    @gl.public.view
    def get_recall_count(self) -> int:
        return int(self.recall_count)

    @gl.public.view
    def list_recalls(self, offset: str, limit: str) -> dict:
        try:
            off = int(offset)
            lim = int(limit)
        except Exception:
            raise Exception("offset and limit must be integers")
        if off < 0:
            raise Exception("offset must be >= 0")
        if lim < 1:
            lim = 1
        if lim > 100:
            lim = 100
        total = int(self.recall_count)
        entries = []
        for i in range(off, min(off + lim, total)):
            rid = self.recall_ids[i]
            r = self.recalls[rid]
            entries.append(
                {
                    "recall_id": rid,
                    "product": r.product,
                    "model_code": r.model_code,
                    "status": r.status,
                    "hazard": r.hazard,
                    "remedy": r.remedy,
                    "model_in_authority": r.model_in_authority,
                    "model_in_manufacturer": r.model_in_manufacturer,
                    "last_checked_at": int(r.last_checked_at),
                }
            )
        return {
            "total": total,
            "offset": off,
            "limit": lim,
            "returned": len(entries),
            "entries": entries,
        }

    @gl.public.view
    def get_check_count(self) -> int:
        return int(self.check_count_total)

    @gl.public.view
    def get_recall_checks(self, recall_id: str) -> dict:
        if recall_id in self.check_index_lists and self.check_index_lists[recall_id]:
            indices = self.check_index_lists[recall_id].split(",")
        else:
            indices = []
        entries = []
        for idx in indices:
            c = self.checks[idx]
            entries.append(
                {
                    "index": int(idx),
                    "checker": c.checker,
                    "kind": c.kind,
                    "authority_active": c.authority_active,
                    "manufacturer_active": c.manufacturer_active,
                    "model_in_authority": c.model_in_authority,
                    "model_in_manufacturer": c.model_in_manufacturer,
                    "hazard": c.hazard,
                    "remedy": c.remedy,
                    "result": c.result,
                    "checked_at": int(c.checked_at),
                }
            )
        return {"recall_id": recall_id, "total": len(entries), "entries": entries}
