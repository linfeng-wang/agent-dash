"""Works out whether Claude's last message leaves you something to decide.

Claude Code says when a turn ends, but not why, so this reads the end of the
message. It can be wrong; the page always shows the question it found.
"""
import re

# Polite endings that need no answer.
POLITE = re.compile(r"anything else|any (other )?questions|does (that|this) (help|make sense)"
                    r"|sound good\?$|how can i help|what would you like to (do|work on)", re.I)
# Requests without a question mark.
REQUEST = re.compile(
    r"\blet me know (which|whether|what|how|when|once)\b"
    r"|\btell me (which|whether|what|how|when|once)\b"
    r"|\bplease (confirm|choose|pick|decide|approve|reply|answer)\b"
    r"|\b(waiting (for|on)|need) your (decision|answer|approval|confirmation|input|go-ahead|choice|ok)\b"
    r"|\bbefore i (continue|proceed|go on|start)\b", re.I)


def find(message: str) -> str:
    """Return the question that ends the message, or "" if there is none."""
    text = re.sub(r"```.*?(```|$)", "", message or "", flags=re.S)
    text = re.sub(r"^\s*(>|\|).*$", "", text, flags=re.M)        # quotes and tables
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)         # links
    text = re.sub(r"\*\*|`+|^\s*#+\s*", "", text, flags=re.M)
    # A question is often followed by its options, so look at a few last blocks.
    ending = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()][-3:]
    for block in reversed(ending):
        sentences = [s.strip(" -\t") for s in re.split(r"(?<=[.!?:])\s+|\n", block)]
        for test in (lambda s: s.rstrip(")\"' ").endswith("?"), REQUEST.search):
            for sentence in reversed(sentences):
                if test(sentence) and not POLITE.search(sentence):
                    return sentence
    return ""
