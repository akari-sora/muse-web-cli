import json
import shutil
import subprocess

import pytest

from muse_web_cli.probes import OBSERVER_JS, _MAP


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required to run the page script")
@pytest.mark.parametrize(
    ("messages", "before", "wait", "expected", "sent"),
    [
        ([('user', '[file:text/plain a] [file:image/png b] hello')], 0, False, (False, 'sent'), 'hello'),
        ([('user', '[file:text/plain a] hello'), ('assistant', 'old'),
          ('user', '[file:text/plain b][file:image/png c] hello'), ('assistant', 'new')],
         1, True, (False, 'reply'), 'hello'),
        ([('user', 'hello'), ('assistant', 'old'), ('user', '[file:text/plain b] hello')],
         1, True, (True, 'reply'), 'hello'),
        ([('user', '[file:text/plain a] hello'), ('assistant', 'old')],
         1, True, (True, 'user'), 'hello'),
        ([("user", "[file:note] hello")], 0, False, (False, "sent"), "[file:note] hello"),
        ([("user", "[file:text/plain a] [file:note] hello")], 0, False, (False, "sent"), "[file:note] hello"),
    ],
)
def test_observer_matches_file_prefixed_user_messages(messages, before, wait, expected, sent):
    script = r'''
const log = {};
const items = input.messages.map(([role, text]) => ({
  getAttribute(name) { return name === 'data-message-role' ? role : null; },
  hasAttribute() { return false; },
  querySelector(selector) {
    if (selector === input.selectors.surrogate) return {textContent: text};
    if (selector === input.selectors.copy && role === 'assistant') return {};
    return null;
  }
}));
global.document = {
  querySelector(selector) { return selector === input.selectors.log ? log : null; },
  querySelectorAll() { return items; }
};
global.MutationObserver = class { observe() {} disconnect() {} };
(async () => {
  const result = await observe({text: input.sent, beforeUserCount: input.before, wait: input.wait, timeoutMs: 10});
  process.stdout.write(JSON.stringify(result));
})().catch(error => { console.error(error); process.exit(1); });
'''
    result = subprocess.run(
        [shutil.which("node")],
        input="const observe = " + OBSERVER_JS + ";\nconst input = " + json.dumps({
            "selectors": _MAP, "messages": messages, "before": before, "wait": wait, "sent": sent,
        }) + ";\n" + script,
        text=True, capture_output=True, check=True, timeout=5,
    )
    outcome = json.loads(result.stdout)
    assert (outcome["timedOut"], outcome["phase"]) == expected
