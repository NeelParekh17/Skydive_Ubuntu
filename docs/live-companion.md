# Working with the live companion

Start `tuxdive gui --compact` or select **Compact Bar** from the tray. Desktop tasks also open the panel. Drag the waveform or empty background to move the pill. Drag any edge or corner to resize it. The arrow opens the composer and replies. Use **⋯** for history, settings or resetting the size. On X11 and XWayland, TuxDive remembers your position and sizes for each view. The **×** hides the panel while work continues. Use the red square to stop.

Hold your configured talk shortcut (normally Ctrl+Space), speak, and release. You can also use the mic or type a correction and press Enter. Hands-free listening remains optional. During a desktop task, try these examples.

| Request | Effect |
| --- | --- |
| “Wait” or “Pause” | Hold new actions. Use Resume to request a fresh observation. |
| “What are you doing?” | Show local progress without a model call. |
| “Quick question, why use this shortcut?” | Ask your configured provider for a separate text reply. |
| “Actually, the second tab” | Discard pending steps and replan with the correction. |
| “Also check the date” | Add to the current goal. |
| “Forget that, open Calendar” | Stop the old task and start the replacement in the same mode. |
| “Stop” | Cancel. On GNOME Wayland the emergency shortcut is Ctrl+Shift+Esc. |

Explicit push-to-talk holds new planner actions during recording and transcription. Editing the correction field holds dispatch until you send or clear the text. A correction also resumes a manually paused task. In hands-free mode, use the wake phrase to address the running task. Unrelated follow-ups can still wait until it finishes.

A question with two alternatives may show **First** and **Second** buttons. These fill the input for review. Press Enter to submit. Approval prompts remain separate. Corrections during Chat update the reply and stay in Chat.

## Boundaries

- An action already sent to an application may finish. Stop cannot undo it. Long external calls can delay a replan.
- The panel requests topmost placement and moves away from pointer targets. Native Wayland may restrict positioning. If the target remains covered, move the panel or hide it.
- Side questions use a separate provider request with the question, current goal and progress. No new screenshot is attached. Responses display as text and cannot issue desktop commands. The provider may count this request toward usage.
- The bundled [session skill](../src/skydive/skills/companion/SKILL.md) guides the planner. Only Drive adds the pointer preference. Guide, Background and Dry-run retain their existing execution limits.
- Up to four recent reply or correction excerpts stay in process memory for 30 minutes. The existing recent-task store still saves task summaries and corrections outside private mode. Explicit facts remain available across restarts. Use “forget everything” to clear TuxDive memory. Chat history is separate.

## Manual checks

1. Open two harmless browser tabs and request a search in Drive. Pause while planning. Check that no new action starts until resumed.
2. Hold the talk shortcut, correct the tab choice, and check that the stale target is skipped. Ask for status during the search.
3. Ask a quick question while working. Verify that its answer does not become a desktop command.
4. Move the panel over the next target and test a click. Check capture exclusion and window positioning on Xorg and GNOME Wayland separately.
5. Stop during transcription. Verify that a late transcript does not start a task. Repeat with a clarification and a pending approval.
