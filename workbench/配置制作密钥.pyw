"""Set the workbench API keys in the current Windows user's Credential Manager."""
import os
import tkinter as tk
from tkinter import ttk
from windows_credentials import read_key, write_key


FIELDS = (("elevenlabs", "ElevenLabs Skyler 英文配音", "ELEVENLABS_API_KEY"),
          ("director", "OpenAI 导演与审片", "DIRECTOR_OPENAI_API_KEY"),
          ("toookens", "Toookens 素材与表情生成", "TOOOKENS_API_KEY"))


def main():
    root = tk.Tk()
    root.title("红帽视频工作台 · 制作密钥")
    root.resizable(False, False)
    panel = ttk.Frame(root, padding=22)
    panel.grid(sticky="nsew")
    ttk.Label(panel, text="配置红帽制作密钥", font=("Microsoft YaHei UI", 14, "bold")).grid(
        row=0, column=0, columnspan=2, sticky="w")
    ttk.Label(panel, text="密钥保存在当前 Windows 用户的凭据管理器。留空可保留现有设置。").grid(
        row=1, column=0, columnspan=2, sticky="w", pady=(6, 14))
    entries = {}
    states = {}
    for i, (service, caption, variable) in enumerate(FIELDS):
        row = 2 + i * 2
        ttk.Label(panel, text=caption).grid(row=row, column=0, sticky="w")
        state = tk.StringVar()
        states[service] = state
        ttk.Label(panel, textvariable=state).grid(row=row, column=1, sticky="e")
        try:
            if os.environ.get(variable, "").strip():
                state.set("工作台环境变量已设置")
            else:
                state.set("本机已保存" if read_key(service) else "待填写")
        except (OSError, UnicodeError):
            state.set("无法读取本机凭据")
        entry = ttk.Entry(panel, width=58, show="●", exportselection=False)
        entry.grid(row=row+1, column=0, columnspan=2, sticky="ew", pady=(4, 13))
        entries[service] = entry

    footer_row = 2 + len(FIELDS) * 2
    feedback = tk.StringVar()
    ttk.Label(panel, textvariable=feedback, wraplength=420).grid(
        row=footer_row, column=0, columnspan=2, sticky="w")

    def save():
        wrote = []
        for service, caption, _ in FIELDS:
            entry = entries[service]
            if not entry.get().strip():
                continue
            try:
                write_key(service, entry.get())
            except (ValueError, OSError) as exc:
                issue = str(exc) if isinstance(exc, ValueError) else "Windows 未能保存此凭据。"
                feedback.set("；".join([*wrote, caption + "：" + issue]))
                entry.focus_set()
                return
            entry.delete(0, "end")
            states[service].set("本机已保存")
            wrote.append(caption + "已保存")
        feedback.set("；".join(wrote) if wrote else "请填写需要保存的密钥。")

    actions = ttk.Frame(panel)
    actions.grid(row=footer_row + 1, column=0, columnspan=2, sticky="e", pady=(12, 0))
    ttk.Button(actions, text="关闭", command=root.destroy).pack(side="left", padx=(0, 8))
    ttk.Button(actions, text="保存到本机", command=save).pack(side="left")
    root.bind("<Return>", lambda event: save())
    root.bind("<Escape>", lambda event: root.destroy())
    entries["elevenlabs"].focus_set()
    root.mainloop()


if __name__ == "__main__":
    main()
