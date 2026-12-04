from dataclasses import dataclass, field
from openai import OpenAI
from main import MODEL_NAME, SYSTEM_PROMPT, FileCache, create_client, run_agent_loop


@dataclass
class Session:
    messages: list[dict] = field(
        default_factory=lambda: [{"role": "system", "content": SYSTEM_PROMPT}]
    )
    file_cache: FileCache = field(default_factory=FileCache)


def run_turn(session: Session, client: OpenAI, prompt: str) -> str:
    """Append the user's message and run one full agent turn on the shared session."""
    turn_start = len(session.messages)
    session.messages.append({"role": "user", "content": prompt})
    try:
        return run_agent_loop(client, session.messages, session.file_cache)
    except BaseException:
        # Roll back partial assistant/tool turns so tool_call_id pairing never breaks.
        del session.messages[turn_start:]
        raise


def run_cli(client: OpenAI) -> None:
    session = Session()
    print(f"Harness REPL ({MODEL_NAME}) — type /help for commands, /exit to quit.")

    while True:
        try:
            text = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nBye!")
            return

        if not text:
            continue
        if text in {"/quit", "/exit"}:
            print("Bye!")
            return
        if text == "/help":
            print("/help  Show commands\n/new   Start a new chat\n/stats Show session size\n/exit  Quit")
            continue
        if text == "/new":
            session = Session()
            print("Started a new chat.")
            continue
        if text == "/stats":
            chars = sum(len(str(m.get("content") or "")) for m in session.messages)
            print(f"Messages: {len(session.messages)} | Raw chars: {chars}")
            continue
        if text.startswith("/"):
            print("Unknown command. Type /help")
            continue

        try:
            answer = run_turn(session, client, text)
            print(f"\nagent> {answer}")
        except KeyboardInterrupt:
            print("\n[Cancelled current turn — session history preserved]")
        except Exception as exc:
            print(f"\n[Error] {exc}")


if __name__ == "__main__":
    run_cli(create_client())
