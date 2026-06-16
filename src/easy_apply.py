"""LinkedIn Easy Apply form automation with review queue (no auto-submit)."""

from __future__ import annotations

import json
import re
import time
from dataclasses import asdict
from pathlib import Path

from playwright.sync_api import (
    BrowserContext,
    Locator,
    Page,
    Playwright,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)

from src.config import PROJECT_ROOT, Settings, get_settings
from src.cv_reader import read_cv_text
from src.database import Database
from src.job_parser import EASY_APPLY_PATTERN, JobParser
from src.logging_config import get_logger
from src.models import ApplyRunStats, CandidateProfile, FilledField, JobRecord
from src.ollama_client import OllamaClient, OllamaError

logger = get_logger("easy_apply")

MODAL_SELECTORS = [
    "div.jobs-easy-apply-modal",
    "div[data-test-modal]",
    ".jobs-easy-apply-content",
]

OVERLAY_DISMISS_SELECTORS = [
    "button[aria-label='Dismiss']",
    "button[aria-label='Cerrar']",
    "button[aria-label='Close']",
    "button:has-text('Dismiss')",
    "button:has-text('Cerrar')",
    "button.artdeco-modal__dismiss",
    "button[data-test-modal-close-btn]",
    "dialog[data-testid='dialog'] button[aria-label='Cerrar']",
    "dialog[data-testid='dialog'] button[aria-label='Close']",
]

REVIEW_PATTERN = re.compile(
    r"review your application|revisar solicitud|revisa tu solicitud",
    re.IGNORECASE,
)
SUBMIT_PATTERN = re.compile(
    r"submit application|enviar solicitud",
    re.IGNORECASE,
)
SAVE_APPLICATION_PATTERN = re.compile(
    r"save this application|guardar esta solicitud|guardar solicitud",
    re.IGNORECASE,
)
ALREADY_APPLIED_PATTERN = re.compile(
    r"\bapplied\b|solicitud enviada|you applied|ya solicit|application submitted|"
    r"submitted resume|fecha de solicitud",
    re.IGNORECASE,
)
NEXT_PATTERN = re.compile(
    r"^(next|continue|review|done|siguiente|continuar|revisar)$",
    re.IGNORECASE,
)
CONTINUE_APPLY_PATTERN = re.compile(
    r"continue application|continuar solicitud|continuar candidatura|resume application",
    re.IGNORECASE,
)
NEXT_BUTTON_PATTERN = re.compile(
    r"^(next|continue|siguiente|continuar)$",
    re.IGNORECASE,
)

OLLAMA_FORM_SYSTEM = (
    "You fill LinkedIn Easy Apply job application forms for a real candidate. "
    "Use the CV text, profile, saved answers, and job details. "
    "Answer in the same language as the form question when possible (Spanish or English). "
    "For radio/select fields, the answer MUST match one of the provided options exactly. "
    "If the profile does not have a direct answer, infer the best honest professional "
    "response from the CV and job context. Never invent credentials not supported by the CV. "
    'Respond ONLY with valid JSON: {"answer": "<your answer>"}'
)


def match_option(answer: str, options: list[str]) -> str | None:
    """Pick the closest option label for radio/select fields."""
    if not options:
        return answer
    normalized = answer.strip().lower()
    for option in options:
        if option.strip().lower() == normalized:
            return option
    for option in options:
        opt_lower = option.strip().lower()
        if normalized in opt_lower or opt_lower in normalized:
            return option
    yes_values = {"yes", "sí", "si", "true"}
    no_values = {"no", "false"}
    if normalized in yes_values:
        for option in options:
            if option.strip().lower() in yes_values:
                return option
    if normalized in no_values:
        for option in options:
            if option.strip().lower() in no_values:
                return option
    return options[0]


def normalize_label(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")


def title_tokens(title: str) -> set[str]:
    stopwords = {"the", "and", "for", "with", "remote", "senior", "junior", "freelance"}
    return {
        word.lower()
        for word in re.findall(r"[a-zA-Z]{3,}", title)
        if word.lower() not in stopwords
    }


def titles_match(expected: str, actual: str, *, min_overlap: float = 0.34) -> bool:
    expected_set = title_tokens(expected)
    actual_set = title_tokens(actual)
    if not expected_set or not actual_set:
        return True
    overlap = len(expected_set & actual_set) / min(len(expected_set), len(actual_set))
    return overlap >= min_overlap


class FieldAnswerResolver:
    """Resolve form field values from profile, answers catalog, or Ollama."""

    def __init__(
        self,
        profile: CandidateProfile,
        ollama: OllamaClient | None = None,
        job: JobRecord | None = None,
        cv_text: str = "",
    ) -> None:
        self.profile = profile
        self.ollama = ollama
        self.job = job
        self.cv_text = cv_text
        self._profile_map = self._build_profile_map()

    def _build_profile_map(self) -> dict[str, str]:
        return {
            "name": self.profile.name,
            "full_name": self.profile.name,
            "first_name": self.profile.name.split()[0] if self.profile.name else "",
            "email": self.profile.email,
            "email_address": self.profile.email,
            "phone": self.profile.phone,
            "mobile_phone": self.profile.phone,
            "mobile_phone_number": self.profile.phone,
            "phone_number": self.profile.phone,
            "country": self.profile.country,
            "english_level": self.profile.english_level,
            "years_python": str(self.profile.years_python),
            "years_java": str(self.profile.years_java),
            "years_experience_python": str(self.profile.years_python),
            "years_experience_java": str(self.profile.years_java),
            "salary_expectation": self.profile.salary_expectation,
            "remote_work": "Yes" if self.profile.remote_only else "No",
        }

    def resolve(
        self,
        label: str,
        field_type: str,
        options: list[str] | None = None,
    ) -> tuple[str | None, str]:
        norm = normalize_label(label)

        for key, value in self._profile_map.items():
            if key in norm or norm in key:
                return value, "profile"

        for key, value in self.profile.answers.items():
            key_norm = normalize_label(key)
            if key_norm in norm or norm in key_norm:
                return value, "answers"

        if "email" in norm:
            return self.profile.email, "profile"
        if "phone" in norm or "mobile" in norm:
            return self.profile.phone, "profile"
        if "english" in norm:
            return self.profile.english_level, "profile"
        if "python" in norm and "year" in norm:
            return str(self.profile.years_python), "profile"
        if "java" in norm and "year" in norm:
            return str(self.profile.years_java), "profile"
        if "salary" in norm or "compensation" in norm:
            return self.profile.salary_expectation, "answers"
        if "visa" in norm or "sponsorship" in norm:
            return self.profile.answers.get("visa_sponsorship_required", "No"), "answers"
        if "relocat" in norm:
            return self.profile.answers.get("willing_to_relocate", "No"), "answers"
        if "authorized" in norm or "legally" in norm:
            return self.profile.answers.get("authorized_to_work_eu", "Yes"), "answers"
        if "remote" in norm:
            return self.profile.answers.get("remote_work", "Yes"), "answers"
        if "gender" in norm:
            return self.profile.answers.get("gender", "Prefer not to say"), "answers"

        if self.ollama is not None:
            try:
                answer = self._ask_ollama(label, field_type, options)
                if answer:
                    if options and field_type in ("radio", "select"):
                        answer = match_option(answer, options) or answer
                    return answer, "ollama"
            except OllamaError as exc:
                logger.warning("Ollama fallback failed for '%s': %s", label, exc)

        return None, "unresolved"

    def _ask_ollama(
        self,
        label: str,
        field_type: str,
        options: list[str] | None,
    ) -> str | None:
        profile_data = {
            "name": self.profile.name,
            "email": self.profile.email,
            "phone": self.profile.phone,
            "country": self.profile.country,
            "english_level": self.profile.english_level,
            "years_python": self.profile.years_python,
            "years_java": self.profile.years_java,
            "remote_only": self.profile.remote_only,
            "preferred_countries": self.profile.preferred_countries,
            "salary_expectation": self.profile.salary_expectation,
            "answers": self.profile.answers,
        }
        job_title = self.job.title if self.job else "Unknown"
        job_company = self.job.company if self.job else "Unknown"
        job_description = ""
        if self.job and self.job.description:
            job_description = self.job.description[:2000]

        prompt = (
            f"Job title: {job_title}\n"
            f"Company: {job_company}\n"
            f"Form field label: {label}\n"
            f"Field type: {field_type}\n"
        )
        if options:
            prompt += f"Options (pick one exactly): {json.dumps(options, ensure_ascii=False)}\n"
        if job_description:
            prompt += f"Job description excerpt:\n{job_description}\n\n"
        prompt += f"Candidate profile:\n{json.dumps(profile_data, indent=2, ensure_ascii=False)}\n"
        if self.cv_text:
            prompt += f"\nCV text:\n{self.cv_text}\n"

        result = self.ollama.chat_json(prompt, OLLAMA_FORM_SYSTEM)
        answer = str(result.get("answer", "")).strip()
        return answer or None


class EasyApplyAgent:
    """Fills LinkedIn Easy Apply forms and saves applications to the review queue."""

    def __init__(
        self,
        settings: Settings | None = None,
        database: Database | None = None,
        parser: JobParser | None = None,
        ollama_client: OllamaClient | None = None,
        profile: CandidateProfile | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.database = database or Database.from_settings(self.settings)
        self.database.init_db()

        if self.settings.auto_submit:
            raise ValueError(
                "AUTO_SUBMIT is not supported in Phase 4. Set AUTO_SUBMIT=false."
            )

        self.parser = parser or JobParser(
            navigation_timeout_ms=self.settings.navigation_timeout_ms
        )
        self.profile = profile or CandidateProfile.from_json(
            self.settings.profile_path, PROJECT_ROOT
        )
        self.ollama = ollama_client
        self.settings.reports_dir.mkdir(parents=True, exist_ok=True)
        self._cv_text = read_cv_text(self.profile.cv_path)
        if self._cv_text:
            logger.info("Loaded CV text for form filling (%d chars)", len(self._cv_text))

    def apply_pending_jobs(
        self,
        *,
        limit: int | None = None,
        job_id: int | None = None,
        source_label: str | None = None,
    ) -> ApplyRunStats:
        stats = ApplyRunStats()
        effective_limit = limit if limit is not None else self.settings.max_apply_per_run

        jobs = self.database.get_jobs_ready_to_apply(
            threshold=self.settings.match_score_threshold,
            limit=effective_limit,
            job_id=job_id,
            source_label=source_label,
        )

        if not jobs:
            label_info = f" [{source_label}]" if source_label else ""
            logger.info("No jobs ready to apply%s", label_info)
            return stats

        label_info = f" [{source_label}]" if source_label else ""
        logger.info("Applying to %d job(s)%s", len(jobs), label_info)

        with sync_playwright() as playwright:
            context = self._launch_context(playwright)
            try:
                page = self._get_or_create_page(context)
                for job in jobs:
                    stats.attempted += 1
                    try:
                        outcome = self._apply_to_job(page, job)
                        if outcome == "queued":
                            stats.queued += 1
                            stats.record(job.source_label, queued=True)
                        elif outcome == "skipped":
                            logger.info("Skipped job id=%s (already applied)", job.id)
                        else:
                            stats.failed += 1
                            stats.record(job.source_label, failed=True)
                    except Exception as exc:
                        stats.failed += 1
                        stats.record(job.source_label, failed=True)
                        logger.exception("Apply failed for job id=%s: %s", job.id, exc)
                        if job.id is not None:
                            self.database.enqueue_application(
                                job.id,
                                status="failed",
                                error_message=str(exc),
                            )
                    self._human_delay()
            finally:
                context.close()

        return stats

    def _apply_to_job(self, page: Page, job: JobRecord) -> str:
        assert job.id is not None
        logger.info("Applying to job id=%s | %s", job.id, job.title)

        page.goto(
            job.job_url,
            wait_until="load",
            timeout=self.settings.navigation_timeout_ms,
        )
        self._human_delay(base_ms=500)

        try:
            self.parser._wait_for_detail_panel(page)
        except PlaywrightTimeoutError:
            logger.warning(
                "Job detail panel did not load (url=%s title=%s)",
                page.url,
                page.title(),
            )

        page_mismatch = self._validate_job_page(page, job)
        if page_mismatch:
            self.database.enqueue_application(
                job.id,
                status="failed",
                error_message=page_mismatch,
            )
            self.database.update_job_status(job.id, "expired")
            logger.warning("Job id=%s skipped: %s", job.id, page_mismatch)
            self._save_screenshot(page, f"apply-mismatch-{job.id}")
            return "failed"

        if self._detect_already_applied(page):
            self.database.enqueue_application(
                job.id,
                status="submitted",
                error_message="Already applied on LinkedIn",
            )
            self.database.update_job_status(job.id, "applied")
            logger.info(
                "Job id=%s already applied on LinkedIn — skipping",
                job.id,
            )
            return "skipped"

        if not self._open_easy_apply_modal(page):
            self.database.enqueue_application(
                job.id,
                status="failed",
                error_message="Could not open Easy Apply modal",
            )
            self._save_screenshot(page, f"apply-open-failed-{job.id}")
            return "failed"

        self._prepare_easy_apply_form(page)

        resolver = FieldAnswerResolver(
            self.profile, self.ollama, job, cv_text=self._cv_text
        )
        filled_fields, reached_review = self._process_form_steps(page, resolver)

        screenshot_path: str | None = None
        if reached_review:
            screenshot_path = self._save_screenshot(page, f"apply-review-{job.id}")

        report_path = self._generate_report(job, filled_fields, screenshot_path)
        summary_json = json.dumps([asdict(f) for f in filled_fields])

        if reached_review:
            self.database.enqueue_application(
                job.id,
                status="ready_for_review",
                report_path=str(report_path),
                screenshot_path=screenshot_path,
                filled_summary=summary_json,
            )
            self.database.update_job_status(job.id, "queued")
            self._close_modal(page)
            logger.info("Queued for review: job id=%s report=%s", job.id, report_path)
            return "queued"

        self.database.enqueue_application(
            job.id,
            status="failed",
            report_path=str(report_path),
            screenshot_path=screenshot_path,
            filled_summary=summary_json,
            error_message="Did not reach review screen",
        )
        self._close_modal(page)
        return "failed"

    def _process_form_steps(
        self,
        page: Page,
        resolver: FieldAnswerResolver,
    ) -> tuple[list[FilledField], bool]:
        filled: list[FilledField] = []
        max_steps = 10

        for step in range(1, max_steps + 1):
            self._dismiss_save_application_prompt(page, discard=False)

            if self._is_review_screen(page):
                logger.info("Reached review screen at step %d", step)
                return filled, True

            step_fields = self._fill_current_step(page, resolver, step)
            filled.extend(step_fields)

            if self._is_review_screen(page):
                return filled, True

            if not self._click_next_button(page, step=step):
                self._dismiss_save_application_prompt(page, discard=False)
                if self._click_next_button(page, step=step):
                    time.sleep(self.settings.easy_apply_step_timeout_ms / 3000)
                    continue
                if self._is_review_screen(page):
                    return filled, True
                logger.warning("No next button found at step %d", step)
                break

            time.sleep(self.settings.easy_apply_step_timeout_ms / 3000)

        return filled, self._is_review_screen(page)

    def _fill_current_step(
        self,
        page: Page,
        resolver: FieldAnswerResolver,
        step: int,
    ) -> list[FilledField]:
        filled: list[FilledField] = []
        modal = self._modal_scope(page)

        self._upload_cv_if_needed(modal)

        fields = self._collect_form_fields(modal)
        for field_info in fields:
            label = field_info["label"]
            field_type = field_info["type"]
            locator = field_info["locator"]
            options = field_info.get("options")

            if field_info.get("filled"):
                continue

            value, source = resolver.resolve(label, field_type, options)
            if value is None:
                logger.debug("Unresolved field: %s (%s)", label, field_type)
                continue

            try:
                self._set_field_value(locator, field_type, value, options)
                filled.append(
                    FilledField(step=step, field=label, value=value, source=source)
                )
            except Exception as exc:
                logger.warning("Failed to fill '%s': %s", label, exc)

        return filled

    def _collect_form_fields(self, modal: Locator) -> list[dict]:
        fields: list[dict] = []
        seen: set[str] = set()

        for input_el in modal.locator(
            "input[type='text'], input[type='tel'], input[type='email'], "
            "input[type='number'], input:not([type]), textarea, select"
        ).all():
            try:
                input_type = input_el.get_attribute("type") or "text"
                if input_type in ("hidden", "submit", "button", "checkbox", "radio"):
                    continue

                label = self._get_field_label(input_el)
                if not label or label in seen:
                    continue
                seen.add(label)

                value = ""
                try:
                    value = input_el.input_value(timeout=1000)
                except Exception:
                    pass

                fields.append({
                    "label": label,
                    "type": input_type,
                    "locator": input_el,
                    "filled": bool(value.strip()),
                })
            except Exception:
                continue

        for select_el in modal.locator("select").all():
            try:
                label = self._get_field_label(select_el)
                if not label or label in seen:
                    continue
                seen.add(label)
                options = select_el.locator("option").all_text_contents()
                fields.append({
                    "label": label,
                    "type": "select",
                    "locator": select_el,
                    "options": [o.strip() for o in options if o.strip()],
                })
            except Exception:
                continue

        for radio in modal.locator("fieldset").all():
            try:
                legend = radio.locator("legend").first
                label = legend.inner_text(timeout=1000).strip() if legend.count() else ""
                if not label or label in seen:
                    continue
                seen.add(label)
                options = radio.locator("label").all_text_contents()
                fields.append({
                    "label": label,
                    "type": "radio",
                    "locator": radio,
                    "options": [o.strip() for o in options if o.strip()],
                })
            except Exception:
                continue

        return fields

    def _get_field_label(self, element: Locator) -> str:
        aria = element.get_attribute("aria-label")
        if aria:
            return aria.strip()

        field_id = element.get_attribute("id")
        if field_id:
            label_el = element.page.locator(f"label[for='{field_id}']").first
            if label_el.count() > 0:
                return label_el.inner_text(timeout=1000).strip()

        placeholder = element.get_attribute("placeholder")
        if placeholder:
            return placeholder.strip()

        name = element.get_attribute("name")
        return name.strip() if name else "unknown_field"

    def _set_field_value(
        self,
        locator: Locator,
        field_type: str,
        value: str,
        options: list[str] | None,
    ) -> None:
        if field_type == "select":
            try:
                locator.select_option(label=value, timeout=3000)
            except Exception:
                if options:
                    locator.select_option(value=options[0], timeout=3000)
            return

        if field_type == "radio":
            option = locator.locator(f"label:has-text('{value}')").first
            if option.count() > 0:
                option.click(timeout=3000)
            elif options:
                locator.locator(f"label:has-text('{options[0]}')").first.click(timeout=3000)
            return

        locator.fill(value, timeout=3000)

    def _upload_cv_if_needed(self, modal: Locator) -> None:
        file_input = modal.locator("input[type='file']").first
        if file_input.count() == 0:
            return

        cv_path = self.profile.cv_path
        if not cv_path.exists():
            cv_path = self.settings.cv_path
        if cv_path.exists():
            try:
                file_input.set_input_files(str(cv_path), timeout=5000)
                logger.info("Uploaded CV: %s", cv_path)
            except Exception as exc:
                logger.warning("CV upload failed: %s", exc)

    def _easy_apply_modal_open(self, page: Page) -> bool:
        for selector in MODAL_SELECTORS:
            locator = page.locator(selector).first
            if locator.count() > 0 and locator.is_visible():
                return True
        return False

    def _get_page_job_title(self, page: Page) -> str | None:
        scope = self.parser._detail_scope(page)
        title = self.parser._first_text(scope, [
            "h1.job-details-jobs-unified-top-card__job-title",
            "h1.t-24",
            "h1",
        ])
        if title:
            return title.strip()
        page_title = page.title()
        if "| LinkedIn" in page_title:
            return page_title.split("| LinkedIn")[0].strip()
        return page_title.strip() or None

    def _validate_job_page(self, page: Page, job: JobRecord) -> str | None:
        on_page = self._get_page_job_title(page)
        if not on_page or not job.title:
            return None
        if titles_match(job.title, on_page):
            return None
        return f"Listing mismatch: DB='{job.title}' page='{on_page}'"

    def _detect_already_applied(self, page: Page) -> bool:
        scope = self.parser._detail_scope(page)
        applied_selectors = [
            "button:has-text('Applied')",
            "button:has-text('Solicitado')",
            "button:has-text('Enviada')",
            "button:has-text('Submitted')",
            ".jobs-s-apply__application-link",
            "a:has-text('View application')",
            "a:has-text('Ver solicitud')",
            "span.jobs-apply-listings__application-status",
        ]
        for selector in applied_selectors:
            element = scope.locator(selector).first
            if element.count() > 0 and element.is_visible():
                logger.info("Detected already-applied marker: %s", selector)
                return True

        for button in scope.locator(
            "button.jobs-apply-button, button[data-view-name='job-apply-button'], "
            "button.jobs-apply-button--top-card"
        ).all():
            try:
                text = button.inner_text(timeout=500).strip()
                aria = button.get_attribute("aria-label") or ""
                label = f"{text} {aria}".strip()
            except Exception:
                continue
            if ALREADY_APPLIED_PATTERN.search(label) and not EASY_APPLY_PATTERN.search(label):
                logger.info("Detected already-applied button: %s", label[:80])
                return True
            if re.search(r"^(applied|solicitado|enviada|submitted)$", text, re.I):
                logger.info("Detected already-applied button text: %s", text)
                return True

        try:
            scope_text = scope.inner_text(timeout=2000)
            if ALREADY_APPLIED_PATTERN.search(scope_text):
                if not EASY_APPLY_PATTERN.search(scope_text):
                    logger.info("Detected already-applied text on job page")
                    return True
        except Exception:
            pass

        return False

    def _easy_apply_main_modal(self, page: Page) -> Locator:
        for selector in MODAL_SELECTORS:
            locator = page.locator(selector).first
            if locator.count() > 0 and locator.is_visible():
                return locator
        return page.locator("div.jobs-easy-apply-modal, [data-test-modal]").first

    def _find_save_application_dialog(self, page: Page) -> Locator | None:
        for heading in ("Save this application", "Guardar esta solicitud"):
            dialog = page.locator("div.artdeco-modal").filter(has_text=heading).last
            if dialog.count() > 0 and dialog.is_visible():
                return dialog
        return None

    def _dismiss_save_application_prompt(
        self,
        page: Page,
        *,
        discard: bool = False,
    ) -> bool:
        """Handle LinkedIn 'Save this application?' dialog blocking the form."""
        dialog = self._find_save_application_dialog(page)
        if dialog is None:
            return False

        if discard:
            for label in ("Discard", "Descartar"):
                btn = dialog.get_by_role("button", name=re.compile(label, re.IGNORECASE))
                if btn.count() > 0 and btn.first.is_visible():
                    btn.first.click(timeout=3000)
                    logger.info("Discarded in-progress Easy Apply application")
                    time.sleep(0.5)
                    return True
            return False

        page.keyboard.press("Escape")
        time.sleep(0.8)
        if self._find_save_application_dialog(page) is None:
            logger.info("Closed 'Save this application?' with Escape — continuing form")
            return True

        close_btn = dialog.locator("button.artdeco-modal__dismiss").first
        if close_btn.count() > 0 and close_btn.is_visible():
            close_btn.click(timeout=3000)
            logger.info("Closed 'Save this application?' via dialog X — continuing form")
            time.sleep(0.8)
            return True

        return False

    def _prepare_easy_apply_form(self, page: Page) -> None:
        for _ in range(3):
            if not self._dismiss_save_application_prompt(page, discard=False):
                break
            time.sleep(0.5)
        try:
            modal = self._easy_apply_main_modal(page)
            modal.locator("footer button").first.wait_for(state="visible", timeout=8000)
        except Exception:
            logger.debug("Easy Apply footer buttons not visible yet")

    def _dismiss_cookie_banners(self, page: Page) -> None:
        if self._easy_apply_modal_open(page):
            return
        for selector in (
            "button:has-text('Accept')",
            "button:has-text('Aceptar')",
            "button:has-text('Agree')",
        ):
            button = page.locator(selector).first
            if button.count() == 0 or not button.is_visible():
                continue
            try:
                button.click(timeout=2000)
                time.sleep(0.3)
            except Exception:
                continue

    def _dismiss_blocking_overlays(self, page: Page) -> None:
        if self._easy_apply_modal_open(page):
            self._dismiss_save_application_prompt(page, discard=False)
            return

        self._dismiss_cookie_banners(page)

    def _click_apply_button(self, button: Locator, page: Page) -> bool:
        for attempt in range(3):
            try:
                button.click(timeout=8000)
                return True
            except Exception as exc:
                logger.debug("Easy Apply click attempt %d failed: %s", attempt + 1, exc)
                if not self._easy_apply_modal_open(page):
                    self._dismiss_cookie_banners(page)
                time.sleep(0.5)
        try:
            button.click(force=True, timeout=5000)
            return True
        except Exception as exc:
            logger.warning("Easy Apply force click failed: %s", exc)
            return False

    def _open_easy_apply_modal(self, page: Page) -> bool:
        if "/login" in page.url or "authwall" in page.url:
            logger.error(
                "LinkedIn session expired or login required. Run: python -m src.cli login"
            )
            return False

        if self._easy_apply_modal_open(page) or self._wait_for_modal(page, timeout_ms=1000):
            logger.info("Easy Apply modal already open")
            return True

        self._dismiss_blocking_overlays(page)
        scope = self.parser._detail_scope(page)

        apply_selectors = (
            "button[data-view-name='job-apply-button']",
            "button[aria-label*='Easy Apply']",
            "button[aria-label*='Solicitud sencilla']",
            "button[aria-label*='Candidatura simplificada']",
            "button.jobs-apply-button",
            "button.jobs-apply-button--top-card",
            "button:has-text('Easy Apply')",
            "button:has-text('Solicitud sencilla')",
        )

        for selector in apply_selectors:
            button = scope.locator(selector).first
            if button.count() == 0 or not button.is_visible():
                continue
            disabled = button.get_attribute("disabled")
            aria_disabled = button.get_attribute("aria-disabled")
            if disabled is not None or aria_disabled == "true":
                continue
            try:
                button.scroll_into_view_if_needed(timeout=3000)
            except Exception:
                pass
            if not self._click_apply_button(button, page):
                continue
            if self._wait_for_modal(page):
                logger.info("Opened Easy Apply via selector: %s", selector)
                return True

        for button in scope.locator("button").all():
            try:
                if not button.is_visible():
                    continue
                text = button.inner_text(timeout=500).strip()
                aria = button.get_attribute("aria-label") or ""
                label = f"{text} {aria}".strip()
            except Exception:
                continue

            if not (
                EASY_APPLY_PATTERN.search(label)
                or CONTINUE_APPLY_PATTERN.search(label)
            ):
                continue

            disabled = button.get_attribute("disabled")
            aria_disabled = button.get_attribute("aria-disabled")
            if disabled is not None or aria_disabled == "true":
                continue

            try:
                button.scroll_into_view_if_needed(timeout=3000)
            except Exception:
                pass
            if not self._click_apply_button(button, page):
                continue
            if self._wait_for_modal(page):
                logger.info("Opened Easy Apply via button label: %s", label[:80])
                return True

        logger.warning(
            "Easy Apply button not found (url=%s easy_apply_detected=%s page_title=%s)",
            page.url,
            self.parser.detect_easy_apply(page),
            self._get_page_job_title(page),
        )
        return False

    def _wait_for_modal(self, page: Page, timeout_ms: int = 15000) -> bool:
        if self._easy_apply_modal_open(page):
            return True

        markers = (
            "Información de contacto",
            "Contact info",
            "Resume",
            "Currículum",
            "Additional Questions",
            "Preguntas adicionales",
        )
        deadline = time.time() + timeout_ms / 1000
        while time.time() < deadline:
            if self._easy_apply_modal_open(page):
                return True
            for selector in MODAL_SELECTORS + ["[role='dialog']"]:
                locator = page.locator(selector).first
                if locator.count() > 0 and locator.is_visible():
                    return True
            for marker in markers:
                locator = page.locator(f"text={marker}").first
                if locator.count() > 0 and locator.is_visible():
                    return True
            time.sleep(0.4)
        return False

    def _modal_scope(self, page: Page) -> Locator:
        return self._easy_apply_main_modal(page)

    def _is_review_screen(self, page: Page) -> bool:
        if self._find_save_application_dialog(page) is not None:
            return False
        modal = self._modal_scope(page)
        try:
            text = modal.inner_text(timeout=2000)
        except Exception:
            return False
        return bool(REVIEW_PATTERN.search(text))

    def _click_next_button(self, page: Page, *, step: int = 0) -> bool:
        if self.settings.auto_submit:
            raise ValueError("Auto-submit is disabled in Phase 4")

        for attempt in range(1, 4):
            self._dismiss_save_application_prompt(page, discard=False)
            if self._find_save_application_dialog(page) is not None:
                logger.warning(
                    "Save-application prompt still blocking step %d (attempt %d)",
                    step,
                    attempt,
                )
                time.sleep(0.8)
                continue

            modal = self._modal_scope(page)

            for pattern in (NEXT_BUTTON_PATTERN, NEXT_PATTERN):
                for button in modal.locator("footer button, .jobs-easy-apply-footer button").all():
                    try:
                        if not button.is_visible():
                            continue
                        text = button.inner_text(timeout=1000).strip()
                    except Exception:
                        continue

                    if not pattern.search(text):
                        continue
                    if SUBMIT_PATTERN.search(text):
                        continue

                    disabled = button.get_attribute("disabled")
                    aria_disabled = button.get_attribute("aria-disabled")
                    if disabled is not None or aria_disabled == "true":
                        logger.debug("Next button disabled at step %d: %s", step, text)
                        continue

                    try:
                        button.scroll_into_view_if_needed(timeout=2000)
                        button.click(timeout=5000)
                        logger.info("Clicked '%s' at step %d", text, step)
                        time.sleep(1)
                        return True
                    except Exception as exc:
                        logger.debug("Next click failed (%s): %s", text, exc)
                        try:
                            button.click(force=True, timeout=3000)
                            logger.info("Force-clicked '%s' at step %d", text, step)
                            time.sleep(1)
                            return True
                        except Exception as force_exc:
                            logger.debug("Force Next click failed: %s", force_exc)

            primary = modal.locator("footer button.artdeco-button--primary").first
            if primary.count() > 0 and primary.is_visible():
                try:
                    text = primary.inner_text(timeout=1000).strip()
                    if SUBMIT_PATTERN.search(text):
                        logger.info("Skipping submit button at step %d", step)
                    elif not SAVE_APPLICATION_PATTERN.search(text):
                        primary.click(timeout=5000)
                        logger.info("Clicked footer primary '%s' at step %d", text, step)
                        time.sleep(1)
                        return True
                except Exception as exc:
                    logger.debug("Footer primary click failed at step %d: %s", step, exc)

        logger.warning("Could not click Next at step %d", step)
        return False

    def _close_modal(self, page: Page) -> None:
        if not self._easy_apply_modal_open(page):
            return

        modal = self._modal_scope(page)
        for selector in (
            "button[aria-label='Dismiss']",
            "button[aria-label='Cerrar']",
            "button.artdeco-modal__dismiss",
        ):
            btn = modal.locator(selector).first
            if btn.count() > 0 and btn.is_visible():
                try:
                    btn.click(timeout=3000)
                    time.sleep(0.5)
                    if self._find_save_application_dialog(page) is not None:
                        self._dismiss_save_application_prompt(page, discard=True)
                    return
                except Exception:
                    pass

    def _generate_report(
        self,
        job: JobRecord,
        filled_fields: list[FilledField],
        screenshot_path: str | None,
    ) -> Path:
        company_slug = re.sub(r"[^a-zA-Z0-9]+", "_", (job.company or "unknown"))[:30]
        report_path = self.settings.reports_dir / f"{job.id}_{company_slug}.md"

        lines = [
            f"# Application Review: {job.title} @ {job.company or 'Unknown'}",
            "",
            f"- Job URL: {job.job_url}",
            f"- Match score: {job.match_score}",
            f"- Status: ready_for_review (NOT submitted)",
            "",
            "## Filled fields",
            "",
            "| Step | Field | Value | Source |",
            "|------|-------|-------|--------|",
        ]

        for field in filled_fields:
            safe_value = field.value.replace("|", "\\|")[:80]
            lines.append(
                f"| {field.step} | {field.field} | {safe_value} | {field.source} |"
            )

        if not filled_fields:
            lines.append("| - | - | No fields filled | - |")

        lines.extend(["", "## Screenshot", ""])
        if screenshot_path:
            lines.append(screenshot_path)
        else:
            lines.append("No screenshot captured")

        report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return report_path

    def _launch_context(
        self,
        playwright: Playwright,
    ) -> BrowserContext:
        user_data_dir = self.settings.browser_user_data_dir
        user_data_dir.mkdir(parents=True, exist_ok=True)

        context = playwright.chromium.launch_persistent_context(
            user_data_dir=str(user_data_dir),
            headless=self.settings.headless,
            slow_mo=self.settings.slow_mo_ms,
            viewport={"width": 1280, "height": 900},
            locale="en-US",
            args=["--disable-blink-features=AutomationControlled"],
        )
        context.set_default_timeout(self.settings.navigation_timeout_ms)
        return context

    @staticmethod
    def _get_or_create_page(context: BrowserContext) -> Page:
        if context.pages:
            return context.pages[0]
        return context.new_page()

    def _human_delay(self, base_ms: int | None = None) -> None:
        import random

        base = base_ms if base_ms is not None else self.settings.action_delay_ms
        jitter = random.randint(-200, 200)
        delay_ms = max(200, base + jitter)
        time.sleep(delay_ms / 1000)

    def _save_screenshot(self, page: Page, name: str) -> str:
        screenshots_dir = self.settings.logs_dir / "screenshots"
        screenshots_dir.mkdir(parents=True, exist_ok=True)
        path = screenshots_dir / f"{name}.png"
        page.screenshot(path=str(path), full_page=True)
        return str(path)
