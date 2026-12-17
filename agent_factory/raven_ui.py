"""Local OpenRouter setup. Read the clipboard only in response to a paste action."""

from concurrent.futures import ThreadPoolExecutor
import tkinter as tk
from tkinter import ttk

from . import raven


class Setup:
	def __init__(self, root, settings, verify):
		self.root = root
		self.verify = verify
		self.done = False
		self.busy = False
		current = raven.options(settings)
		root.title("Agent Factory | Raven-1 setup (Decisions v1)")
		root.resizable(False, False)
		panel = ttk.Frame(root, padding=22)
		panel.grid()
		ttk.Label(panel, text="Connect Raven-1 through OpenRouter", font=("Segoe UI", 14, "bold")).grid(row=0, columnspan=2, sticky="w")
		ttk.Label(panel, text="Verification sends a synthetic example only. The standard route can incur charges.").grid(row=1, columnspan=2, sticky="w", pady=(5, 16))
		ttk.Label(panel, text="Model").grid(row=2, column=0, sticky="w")
		ttk.Label(panel, text="Timeout (seconds)").grid(row=2, column=1, sticky="w")
		self.model = tk.StringVar(value=current["model"])
		self.timeout = tk.StringVar(value=str(current["timeout_s"]))
		ttk.Combobox(panel, textvariable=self.model, values=raven.MODELS, state="readonly", width=38).grid(row=3, column=0, sticky="ew", padx=(0, 12))
		ttk.Entry(panel, textvariable=self.timeout, width=15).grid(row=3, column=1, sticky="ew")
		ttk.Label(panel, text="OpenRouter API key").grid(row=4, columnspan=2, sticky="w", pady=(15, 3))
		self.key = tk.StringVar()
		self.message = tk.StringVar(value="Paste a key, or leave blank to keep your existing key.")
		self.entry = ttk.Entry(panel, textvariable=self.key, show="*", width=42, exportselection=False)
		self.entry.grid(row=5, column=0, sticky="ew", padx=(0, 12))
		self.key.trace_add("write", self.changed)
		self.entry.bind("<<Paste>>", self.paste)
		self.entry.bind("<Control-v>", self.paste)
		self.entry.bind("<Control-V>", self.paste)
		self.entry.bind("<Shift-Insert>", self.paste)
		ttk.Button(panel, text="Paste key", command=self.paste).grid(row=5, column=1, sticky="ew")
		ttk.Label(panel, textvariable=self.message, wraplength=460).grid(row=6, columnspan=2, sticky="w", pady=(8, 4))
		ttk.Label(panel, text="Windows protects the saved key for your user account.").grid(row=7, columnspan=2, sticky="w")
		ttk.Button(panel, text="Close", command=self.close).grid(row=8, column=0, sticky="e", padx=12, pady=(16, 0))
		self.submit = ttk.Button(panel, text="Verify and save", command=self.save)
		self.submit.grid(row=8, column=1, sticky="ew", pady=(16, 0))
		root.bind("<Return>", self.save)
		root.bind("<Escape>", self.close)
		root.protocol("WM_DELETE_WINDOW", self.close)

	def changed(self, *_):
		if not self.busy and not self.done:
			n = len(self.key.get().strip())
			self.message.set(f"{n} characters received." if n else "No new key. Enter keeps the current key.")

	def paste(self, event=None):
		if not self.busy and not self.done:
			try:
				value = self.root.clipboard_get().strip()
				if value:
					self.key.set(value)
					self.entry.icursor("end")
				else:
					self.message.set("Clipboard is empty. Copy your API key and try again.")
			except tk.TclError:
				self.message.set("Clipboard text unavailable. Copy your API key and try again.")
		return "break"

	def close(self, event=None):
		if not self.busy:
			self.root.destroy()

	def save(self, event=None):
		if self.done:
			return self.close()
		if self.busy:
			return
		value = self.timeout.get().strip()
		if value and (not value.isdecimal() or len(value) > 3 or not 1 <= int(value) <= 300):
			self.message.set("Timeout must be a whole number from 1 to 300.")
			return
		self.busy = True
		self.submit.state(["disabled"])
		self.entry.state(["disabled"])
		self.message.set("Checking Raven-1 with a synthetic example...")
		self.verify(self.model.get(), int(value) if value else None, self.key.get().strip())

	def finish(self, message, success):
		self.busy = False
		self.done = success
		self.key.set("")
		self.message.set(message)
		if not success:
			self.entry.state(["!disabled"])
			self.submit.state(["!disabled"])
			self.entry.focus_set()


def run(settings):
	root = tk.Tk()
	with ThreadPoolExecutor(max_workers=1) as pool:
		def verify(model, timeout, entered):
			opts = raven.options({"openrouter": {"model": model, "timeout_s": timeout or raven.options(settings)["timeout_s"]}})
			future = pool.submit(raven.activate, opts, entered)

			def check():
				if not future.done():
					root.after(100, check)
					return
				try:
					result = future.result()
				except RuntimeError as exc:
					dialog.finish(str(exc), False)
				except Exception:
					dialog.finish("Unable to verify access or save local preferences.", False)
				else:
					dialog.finish("Raven online. Verified " + result["model"] + ". You can close this window.", True)

			root.after(100, check)

		dialog = Setup(root, settings, verify)
		root.lift()
		root.attributes("-topmost", True)
		root.after(500, lambda: root.attributes("-topmost", False))
		root.after(150, dialog.entry.focus_force)
		root.mainloop()
	return 0 if dialog.done else 1
