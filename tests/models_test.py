"""Checks the Models list's on/off switches (mwp/models.py) on a throwaway queue: a model switched off has its waiting
rounds removed from the queue (its finished runs untouched), switching it back on puts them back, discovery queues
nothing for it, and the queue's move buttons step past it.  Run: python3 tests/models_test.py"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="mwp-models-test-"))
os.environ["MWP_DATA"] = str(TMP / "data")
sys.path.insert(0, str(ROOT))
from mwp import config, discover, models, queue  # noqa: E402  (after MWP_DATA is set)

passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print("ok   " + name)
    else:
        failed += 1
        print("FAIL " + name + (f": {detail}" if detail else ""))


ROUNDS = sorted((ROOT / "prompts" / "site").glob("*.md"))[:3]
assert len(ROUNDS) == 3, "needs three round prompts in prompts/site/ (./mw prompts sync)"

# A model discovery found (its rounds name it in their source), and one queued by hand
discover.save("flint-1.1", released="2026-12-02", rank=1, status="queued", engine="ollama",
              model_id="flint-1.1:40b-a2b-nvfp4", effort="high")
found = [queue.add("flint-1.1:40b-a2b-nvfp4", str(p), "high", engine="ollama", source="discovery: flint-1.1")[0]
         for p in ROUNDS]
by_hand = [queue.add("qwen4:35b-a3b", str(p), "high", engine="ollama")[0] for p in ROUNDS]
check("the test queue has six rounds", all(found + by_hand) and len(queue.ready()) == 6)

# One Flint round has already run: it's in History and must stay as it is
ran, _ = queue.add("flint-1.1:40b-a2b-nvfp4", str(sorted((ROOT / "prompts" / "site").glob("*.md"))[3]), "high",
                   engine="ollama", source="discovery: flint-1.1")
queue.start(ran, 1)
queue.finish(ran, "done", "complete", result="complete")
before = dict(queue.get(ran))

waiting = lambda: sorted(j["id"] for j in queue.waiting_order())   # noqa: E731
n = models.switch("flint-1.1", False)
check("switching a model off removes its waiting rounds from the queue", n == 3 and waiting() == sorted(by_hand),
      (n, waiting()))
check("...marked as removed by the switch", all(queue.get(i)["status"] == "cancelled"
                                                and queue.get(i)["detail"] == models.OFF_NOTE for i in found))
check("its finished run (History) isn't touched", dict(queue.get(ran)) == before)
check("switching it off again removes nothing more", models.switch("flint-1.1", False) == 0)
n = models.switch("flint-1.1", True)
check("switching it back on puts its rounds back in the queue, as they were", n == 3 and waiting() == sorted(found + by_hand)
      and all(queue.get(i)["status"] == "queued" for i in found), (n, waiting()))
check("...and History still isn't touched", dict(queue.get(ran)) == before)
lost, _ = queue.cancel(by_hand[0])
models.switch("qwen4:35b-a3b", False)
models.switch("qwen4:35b-a3b", True)
check("a round you removed yourself stays removed when its model is switched back on",
      queue.get(lost)["status"] == "cancelled" and queue.get(lost)["detail"] == "removed from the queue")
queue.update(lost, status="queued", detail=None)


def runnable():
    off = models.checker()
    return [j["id"] for j in queue.ready() if not off(j)]


check("with every model on, every round can run", sorted(runnable()) == sorted(found + by_hand))

models.set_on("flint-1.1", False)
check("the worker's second guard skips a switched-off model's rounds even before they're removed",
      sorted(runnable()) == sorted(by_hand), runnable())
added, _ = queue.add("flint-1.1:40b-a2b-nvfp4", str(sorted((ROOT / "prompts" / "site").glob("*.md"))[4]), "high",
                     engine="ollama")
check("rounds queued while a model is off leave the queue on the worker's next pass",
      models.remove_rounds() == {"flint-1.1": 4} and queue.get(added)["status"] == "cancelled")
check("the switch is saved in the settings", config.settings()["models_off"] == ["flint-1.1"])
check("discovery queues no rounds for it", discover.queue_rounds(discover.get("flint-1.1"), log=lambda m: None) == [])
check("its own jobs are found by model id too", models.checker()(dict(queue.get(found[0]), source="by hand")))

# Move buttons step past the switched-off rounds the dashboard lists last
off = models.checker()
queue.move(by_hand[2], "top", skip=off)
order = [j["id"] for j in queue.waiting_order() if not off(j)]
check("moving a round to the top puts it first among those that run", order[0] == by_hand[2], order)

models.set_on("qwen4:35b-a3b", False)
check("a model queued by hand can be switched off too", runnable() == [], runnable())

models.switch("flint-1.1", True)
models.switch("qwen4:35b-a3b", True)
check("switched back on, all its rounds can run again", sorted(runnable()) == sorted(found + by_hand + [added]),
      runnable())
check("nothing is left switched off", models.off() == set() and config.settings()["models_off"] == [])

for bad in ("", None, " "):
    try:
        models.set_on(bad, False)
        check(f"a missing model name ({bad!r}) is refused", False)
    except ValueError:
        check(f"a missing model name ({bad!r}) is refused", True)
try:
    models.set_on("flint-1.1", "off")
    check("on/off must be true or false", False)
except ValueError:
    check("on/off must be true or false", True)

# A round whose prompt changed on the site while its model was switched off comes back with the new prompt
changing = TMP / "changing-round.md"
changing.write_text(ROUNDS[0].read_text() + "\nOld wording.\n")
later, _ = queue.add("flint-1.1:40b-a2b-nvfp4", str(changing), "high", engine="ollama", source="discovery: flint-1.1")
models.switch("flint-1.1", False)
changing.write_text(ROUNDS[0].read_text() + "\nNew wording on the site.\n")
models.switch("flint-1.1", True)
check("switched back on, a round whose prompt changed meanwhile runs the new prompt",
      queue.get(later)["status"] == "queued" and queue.get(later)["prompt_text"].endswith("New wording on the site.\n"),
      queue.get(later)["prompt_text"][-60:])

check("discovery's job sources are read back to the model",
      models.discovery_key("discovery: flint-1.1 (first look)") == "flint-1.1"
      and models.discovery_key("discovery test: medgemma2") == "medgemma2" and models.discovery_key("by hand") is None)

print(f"\n{passed} passed, {failed} failed  (test folder: {TMP})")
sys.exit(1 if failed else 0)
