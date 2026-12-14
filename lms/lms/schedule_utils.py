# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

"""Shared availability-window helpers for LMS Quiz and LMS Assignment."""

from __future__ import annotations

from zoneinfo import ZoneInfo

import frappe
from frappe import _
from frappe.utils import add_days, cint, get_datetime, get_system_timezone, now_datetime


def validate_schedule_fields(doc) -> None:
	"""DocType validate for enable_scheduling / schedule_start / schedule_end.

	When scheduling is off, clear start/end so stale values are not kept.
	When on, start is required and end (if set) must be after start.
	"""
	if not doc.enable_scheduling:
		doc.schedule_start = None
		doc.schedule_end = None
		return

	if getattr(doc, "scheduling_type", "Fixed") == "Based on Enrollment":
		if doc.days_after_enrollment in (None, ""):
			frappe.throw(_("Days After Enrollment is required when scheduling is based on enrollment."))
		if cint(doc.days_after_enrollment) < 0:
			frappe.throw(_("Days After Enrollment must be 0 or more."))
		doc.schedule_start = None
		doc.schedule_end = None
		return

	if not doc.schedule_start:
		frappe.throw(_("Schedule Start is required when scheduling is enabled."))

	if doc.schedule_end:
		start = get_datetime(doc.schedule_start)
		end = get_datetime(doc.schedule_end)
		if end <= start:
			frappe.throw(_("Schedule End must be after Schedule Start."))


def get_schedule_block_reason(
	enable_scheduling,
	schedule_start,
	schedule_end,
	*,
	now=None,
	scheduling_type="Fixed",
	days_after_enrollment=0,
	quiz=None,
	course=None,
	batch=None,
	user=None,
) -> str | None:
	"""Return 'not_started', 'ended', or None if the window is open."""
	if not enable_scheduling:
		return None

	now = now or now_datetime()
	if scheduling_type == "Based on Enrollment":
		schedule_start = get_quiz_enrollment_start(
			quiz, course=course, batch=batch, user=user, days_after_enrollment=days_after_enrollment
		)
		if not schedule_start:
			return "not_started"
	if schedule_start and now < get_datetime(schedule_start):
		return "not_started"
	if schedule_end and now > get_datetime(schedule_end):
		return "ended"
	return None


def assert_within_schedule(
	enable_scheduling,
	schedule_start,
	schedule_end,
	*,
	label: str | None = None,
	scheduling_type="Fixed",
	days_after_enrollment=0,
	quiz=None,
	course=None,
	batch=None,
	user=None,
) -> None:
	"""Throw if the current time is outside the availability window."""
	reason = get_schedule_block_reason(
		enable_scheduling,
		schedule_start,
		schedule_end,
		scheduling_type=scheduling_type,
		days_after_enrollment=days_after_enrollment,
		quiz=quiz,
		course=course,
		batch=batch,
		user=user,
	)
	if not reason:
		return

	item = label or _("This item")
	if reason == "not_started":
		if scheduling_type == "Based on Enrollment":
			frappe.throw(_("This quiz is not available yet."), frappe.ValidationError)
		frappe.throw(
			_("{0} opens on {1}.").format(item, frappe.format(schedule_start, {"fieldtype": "Datetime"})),
			frappe.ValidationError,
		)
	frappe.throw(
		_("The schedule for {0} has ended.").format(item),
		frappe.ValidationError,
	)


def assert_doc_within_schedule(doc, *, label: str | None = None) -> None:
	"""Convenience wrapper for a quiz/assignment document or dict."""
	assert_within_schedule(
		doc.get("enable_scheduling") if hasattr(doc, "get") else getattr(doc, "enable_scheduling", 0),
		doc.get("schedule_start") if hasattr(doc, "get") else getattr(doc, "schedule_start", None),
		doc.get("schedule_end") if hasattr(doc, "get") else getattr(doc, "schedule_end", None),
		label=label,
		scheduling_type=doc.get("scheduling_type") if hasattr(doc, "get") else getattr(doc, "scheduling_type", "Fixed"),
		days_after_enrollment=doc.get("days_after_enrollment") if hasattr(doc, "get") else getattr(doc, "days_after_enrollment", 0),
		quiz=doc.get("name") if hasattr(doc, "get") else getattr(doc, "name", None),
		course=doc.get("course") if hasattr(doc, "get") else getattr(doc, "course", None),
		batch=doc.get("batch") if hasattr(doc, "get") else getattr(doc, "batch", None),
	)


def get_quiz_enrollment_start(
	quiz, *, course=None, batch=None, user=None, days_after_enrollment=0
):
	if not quiz:
		return None
	user = user or frappe.session.user

	if batch:
		attached = frappe.db.exists(
			"LMS Assessment",
			{
				"parent": batch,
				"parenttype": "LMS Batch",
				"assessment_type": "LMS Quiz",
				"assessment_name": quiz,
			},
		)
		if not attached:
			frappe.throw(_("This quiz is not attached to the selected batch."), frappe.PermissionError)
		creation = frappe.db.get_value(
			"LMS Batch Enrollment", {"batch": batch, "member": user}, "creation"
		)
		return add_days(get_datetime(creation), cint(days_after_enrollment)) if creation else None

	if course:
		quiz_course = frappe.db.get_value("LMS Quiz", quiz, "course")
		if not quiz_course:
			lesson = frappe.db.get_value("LMS Quiz", quiz, "lesson")
			chapter = frappe.db.get_value("Course Lesson", lesson, "chapter") if lesson else None
			quiz_course = frappe.db.get_value("Course Chapter", chapter, "course") if chapter else None
		if quiz_course != course:
			frappe.throw(_("This quiz does not belong to the selected course."), frappe.PermissionError)
		creation = frappe.db.get_value(
			"LMS Enrollment", {"course": course, "member": user}, "creation", order_by="creation asc"
		)
		return add_days(get_datetime(creation), cint(days_after_enrollment)) if creation else None

	return None


def datetime_to_iso(value) -> str | None:
	"""Convert a naive system-timezone Datetime to an offset-bearing ISO string.

	Learners' browsers must not treat schedule boundaries as local wall clocks;
	ISO with an explicit offset keeps client and server windows aligned.
	"""
	if not value:
		return None
	dt = get_datetime(value)
	if dt.tzinfo is None:
		dt = dt.replace(tzinfo=ZoneInfo(get_system_timezone()))
	return dt.isoformat()


def enrich_schedule_payload(doc: dict) -> dict:
	"""Attach schedule_block_reason and offset-aware ISO timestamps for the UI."""
	course = doc.pop("schedule_course", None)
	batch = doc.pop("schedule_batch", None)
	effective_start = doc.get("schedule_start")
	if doc.get("scheduling_type", "Fixed") == "Based on Enrollment":
		effective_start = get_quiz_enrollment_start(
			doc.get("name"), course=course, batch=batch, days_after_enrollment=doc.get("days_after_enrollment", 0)
		)
	doc["schedule_block_reason"] = get_schedule_block_reason(
		doc.get("enable_scheduling"),
		effective_start,
		doc.get("schedule_end"),
		scheduling_type=doc.get("scheduling_type", "Fixed"),
		days_after_enrollment=doc.get("days_after_enrollment", 0),
		quiz=doc.get("name"),
		course=course,
		batch=batch,
	)
	doc["schedule_start_iso"] = datetime_to_iso(effective_start)
	doc["schedule_end_iso"] = datetime_to_iso(doc.get("schedule_end"))
	return doc
