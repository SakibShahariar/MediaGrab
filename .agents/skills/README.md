# Repository UI design skills

| Skill | Intended use | Upstream |
|---|---|---|
| `gtk-ui-ux-engineer` | Primary guidance for MediaGrab's GTK4/libadwaita frontend | [gotar/opencode-config](https://github.com/gotar/opencode-config/tree/master/skills/gtk-ui-ux-engineer) |
| `qt-ui-design` | Qt/QML design and UX audits | [TheQtCompanyRnD/agent-skills](https://github.com/TheQtCompanyRnD/agent-skills/tree/main/skills/qt-ui-design) |
| `qt-qml` | QML implementation and review | [TheQtCompanyRnD/agent-skills](https://github.com/TheQtCompanyRnD/agent-skills/tree/main/skills/qt-qml) |
| `screenshot-to-qml` | Screenshot/mockup/HTML reconstruction into Qt Quick | [ozaysahin/screenshot-to-qml](https://github.com/ozaysahin/screenshot-to-qml/tree/27196cc76d9df415f858fb1242f0625cbd9d13d1/skills/screenshot-to-qml) |
| `py-side6-gui-design` | PySide6/PyQt desktop UI design; not the current GTK implementation | [Joey-1123/opencode-v2-skills](https://github.com/Joey-1123/opencode-v2-skills/tree/main/skills/py-side6-gui-design) |

## Vendoring scope

Each directory contains the upstream `SKILL.md` and its corresponding licence. The GTK skill includes its prompt and reference guides; the PySide6 skill includes its reference guides, audit/generation scripts, and small template assets; the Qt QML skill includes its platform note; and screenshot-to-QML includes its reference guides. Large screenshot-to-QML measurement/generation/rendering scripts and example/binary assets remain upstream. Retrieve only the resources needed for a task from the linked upstream directory and preserve their licences. The screenshot-to-QML workflow is not independently executable from this vendored copy until those upstream scripts are fetched.

## Selection rules

- Prefer GTK guidance for MediaGrab UI work because the shipped frontend is GTK4/libadwaita.
- Use Qt/QML and screenshot-to-QML skills only for Qt-related tasks or explicit future ports/prototypes.
- Use PySide6 guidance only when the task actually targets PySide6/PyQt; translate general UX principles rather than copying Qt Widgets code into GTK.
- A skill is guidance, not permission to replace the application's toolkit or architecture.
