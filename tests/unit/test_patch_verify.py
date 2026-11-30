"""Property-based verification of patch invariants (PRD §7.6, §12.4) using hypothesis."""

from hypothesis import given, settings
from hypothesis import strategies as st

from axiom.services.patch_service import PatchCandidate, get_patch_generator

gen = get_patch_generator()

TRIGGERS = [
    'cur.execute(f"SELECT * FROM t WHERE id={x}")',
    "subprocess.run(c, shell=True)",
    "os.system(c)",
    "pickle.loads(b)",
    "yaml.load(b)",
    "open(request.args['f'])",
    'token = "abc123def"',
    "d.get(k).v",
    "self.n += 1",
    "eval(s)",
    "hashlib.md5(b)",
]


@settings(max_examples=60, deadline=None)
@given(st.sampled_from(TRIGGERS), st.text(alphabet="abc \n#", max_size=20))
def test_verified_candidates_compile_and_change_code(trigger, noise):
    code = f"{noise}\n{trigger}\n"
    for c in gen.generate(code):
        assert 0.0 <= c.confidence <= 1.0
        if c.verified:
            compile(c.patched_file, "x", "exec")
            assert c.patched_file != code and c.diff
            assert c.test_results == {"compiles": 1, "pattern_removed": 1, "scope_preserved": 1}
        else:
            assert c.diff == "" or c.test_results is not None


@settings(max_examples=100, deadline=None)
@given(st.text(max_size=200))
def test_generate_never_raises_on_arbitrary_text(code):
    result = gen.generate(code)
    assert all(isinstance(c, PatchCandidate) for c in result)
    for c in result:
        if c.verified:
            compile(c.patched_file, "x", "exec")


@settings(max_examples=40, deadline=None)
@given(st.text(max_size=80), st.sampled_from(["python", "javascript", "java", "go", "rust", ""]))
def test_generate_any_language(code, lang):
    assert isinstance(gen.generate(code, language=lang), list)


@settings(max_examples=40, deadline=None)
@given(st.lists(st.sampled_from(TRIGGERS), min_size=1, max_size=6))
def test_apply_all_always_compiles_when_input_does(lines):
    code = "import os, subprocess, pickle, yaml, hashlib\n" + "\n".join(lines) + "\n"
    out = gen.apply_all(code, gen.generate(code))
    compile(out, "x", "exec")
