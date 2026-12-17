"""Build task definitions without installing them; installation is explicit."""

import os
import re
import shlex
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

WEEKDAYS = {"SUN": "Sunday", "MON": "Monday", "TUE": "Tuesday", "WED": "Wednesday", "THU": "Thursday", "FRI": "Friday", "SAT": "Saturday"}
TIME = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")



def definition(config, root):

	settings = config["schedule"]
	time = settings["daily_time"]

	if not isinstance(time, str) or not TIME.fullmatch(time):
		raise ValueError("schedule.daily_time must be HH:MM")

	# A logon trigger without a user means "any user" and needs admin rights; scope it to the current user.
	user = f'{os.environ.get("USERDOMAIN", "")}\\{os.environ.get("USERNAME", "")}' if os.environ.get("USERNAME") else None

	return {"name": "agent-factory-run", "command": "powershell.exe", "arguments": f'-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "{root / "af.ps1"}" -Scheduled run', "working_directory": str(root), "daily_time": time, "at_logon": settings["at_logon"], "ac_power_only": settings["ac_power_only"], "start_when_available": True, "user": user}



def weekly_definition(config, root):

	settings = config["extract"]
	day = settings["weekly_day"]
	time = settings["weekly_time"]

	if not isinstance(day, str) or day not in WEEKDAYS:
		raise ValueError("extract.weekly_day must be SUN, MON, TUE, WED, THU, FRI or SAT")

	if not isinstance(time, str) or not TIME.fullmatch(time):
		raise ValueError("extract.weekly_time must be HH:MM")

	task = definition(config, root)

	del task["daily_time"]

	return {**task, "name": "agent-factory-weekly", "arguments": task["arguments"].removesuffix(" run") + " weekly", "weekly_day": day, "weekly_time": time, "at_logon": False}



def xml(task):

	namespace = "http://schemas.microsoft.com/windows/2004/02/mit/task"

	ET.register_namespace("", namespace)

	root = ET.Element(f"{{{namespace}}}Task", {"version": "1.2"})
	triggers = ET.SubElement(root, "Triggers")
	calendar = ET.SubElement(triggers, "CalendarTrigger")
	time = task["weekly_time"] if "weekly_day" in task else task["daily_time"]

	ET.SubElement(calendar, "StartBoundary").text = f"2020-01-01T{time}:00"

	ET.SubElement(calendar, "Enabled").text = "true"

	if "weekly_day" in task:

		interval = ET.SubElement(calendar, "ScheduleByWeek")

		ET.SubElement(interval, "WeeksInterval").text = "1"

		ET.SubElement(ET.SubElement(interval, "DaysOfWeek"), WEEKDAYS[task["weekly_day"]])
	else:
		ET.SubElement(ET.SubElement(calendar, "ScheduleByDay"), "DaysInterval").text = "1"

	if task["at_logon"]:

		logon = ET.SubElement(triggers, "LogonTrigger")

		ET.SubElement(logon, "Enabled").text = "true"

		if task.get("user"):
			ET.SubElement(logon, "UserId").text = task["user"]

	principals = ET.SubElement(root, "Principals")
	principal = ET.SubElement(principals, "Principal", {"id": "Author"})

	if task.get("user"):
		ET.SubElement(principal, "UserId").text = task["user"]

	ET.SubElement(principal, "LogonType").text = "InteractiveToken"
	ET.SubElement(principal, "RunLevel").text = "LeastPrivilege"

	settings = ET.SubElement(root, "Settings")

	for key, value in {"MultipleInstancesPolicy": "IgnoreNew", "DisallowStartIfOnBatteries": str(task["ac_power_only"]).lower(), "StopIfGoingOnBatteries": str(task["ac_power_only"]).lower(), "StartWhenAvailable": "true", "ExecutionTimeLimit": "PT6H"}.items():

		ET.SubElement(settings, key).text = value

	action = ET.SubElement(ET.SubElement(root, "Actions", {"Context": "Author"}), "Exec")

	for key, value in (("Command", task["command"]), ("Arguments", task["arguments"]), ("WorkingDirectory", task["working_directory"])):

		ET.SubElement(action, key).text = value

	return ET.tostring(root, encoding="unicode")



def preview(config, root):

	daily = definition(config, root)
	weekly = weekly_definition(config, root)

	if os.name == "nt":
		# A self-contained command recreates the XML without relying on a temp file.
		import base64

		commands = []

		for task in (daily, weekly):

			encoded = base64.b64encode(xml(task).encode("utf-16le")).decode("ascii")

			commands.append(f'powershell.exe -NoProfile -Command "Register-ScheduledTask -TaskName {task["name"]} -Xml ([Text.Encoding]::Unicode.GetString([Convert]::FromBase64String(\'{encoded}\'))) -Force"')

		return "\n".join(commands)

	command = shlex.quote(str(root / "af"))
	daily_hour, daily_minute = map(int, daily["daily_time"].split(":"))
	weekly_hour, weekly_minute = map(int, weekly["weekly_time"].split(":"))
	day = tuple(WEEKDAYS).index(weekly["weekly_day"])

	return f"{daily_minute} {daily_hour} * * * {command} run\n{weekly_minute} {weekly_hour} * * {day} {command} weekly"



def install(config, root):
	if os.name != "nt":
		raise RuntimeError("Add the printed crontab lines manually on POSIX")

	tasks = (definition(config, root), weekly_definition(config, root))

	with tempfile.TemporaryDirectory(prefix="af-schedule-") as temporary:

		path = Path(temporary) / "task.xml"

		for task in tasks:
			path.write_text(xml(task), encoding="utf-16")

			result = subprocess.run(["schtasks", "/Create", "/TN", task["name"], "/XML", str(path), "/F"], timeout=30, capture_output=True)

			if result.returncode:
				raise RuntimeError("schtasks could not create " + task["name"] + ": " + result.stderr.decode("mbcs", errors="replace").strip())
