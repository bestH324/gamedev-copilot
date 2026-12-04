"""tree-sitter C# 解析测试：符号口径、行号、docstring、目录过滤。"""

from pathlib import Path

from core.code_parser import iter_repo_files, parse_file, parse_source

DEMO_SKILL = """using UnityEngine;

namespace Battle
{
    public class Skill
    {
        public int CoolDown { get; private set; }

        public float RemainingSeconds => CoolDown * 0.1f;

        public void UpdateCooldown(float deltaTime)
        {
            CoolDown -= Mathf.RoundToInt(deltaTime);
        }
    }
}
"""


def test_parse_demo_skill_symbols() -> None:
    parsed = parse_source(DEMO_SKILL.encode("utf-8"), path="Assets/Scripts/Battle/Skill.cs")

    assert parsed.has_errors is False
    assert parsed.lang == "csharp"
    assert [item.kind for item in parsed.symbols] == [
        "class",
        "property",
        "property",
        "method",
    ]
    assert [item.fqn for item in parsed.symbols] == [
        "Battle.Skill",
        "Battle.Skill.CoolDown",
        "Battle.Skill.RemainingSeconds",
        "Battle.Skill.UpdateCooldown",
    ]

    skill = parsed.symbols[0]
    assert skill.signature == "public class Skill"
    assert (skill.start_line, skill.end_line) == (5, 15)

    method = parsed.symbols[-1]
    assert method.signature == "void UpdateCooldown(float deltaTime)"
    assert (method.start_line, method.end_line) == (11, 14)


def test_parse_nested_types_docstring_and_members() -> None:
    source = """namespace Game.Battle
{
    /// <summary>Entity base.</summary>
    public abstract class Entity
    {
        public const int MaxHp = 100;
        public Entity(string name) { }
        public int Hp { get; private set; }
        public event System.Action Died;
        public void Tick(float dt) { }
        enum Kind { A, B }
        record Pair(int X, int Y);
    }
}
"""
    parsed = parse_source(source.encode("utf-8"), path="Entity.cs")
    by_fqn = {item.fqn: item for item in parsed.symbols}

    entity = by_fqn["Game.Battle.Entity"]
    assert entity.kind == "class"
    assert entity.docstring == "/// <summary>Entity base.</summary>"

    assert by_fqn["Game.Battle.Entity.MaxHp"].kind == "field"
    assert by_fqn["Game.Battle.Entity.Entity"].kind == "constructor"
    assert by_fqn["Game.Battle.Entity.Hp"].signature == "public int Hp { get; set; }"
    assert by_fqn["Game.Battle.Entity.Died"].kind == "event"
    assert by_fqn["Game.Battle.Entity.Tick"].signature == "void Tick(float dt)"
    assert by_fqn["Game.Battle.Entity.Kind"].kind == "enum"
    assert by_fqn["Game.Battle.Entity.Kind.A"].kind == "enum_member"
    assert by_fqn["Game.Battle.Entity.Pair"].kind == "record"


def test_iter_repo_files_skips_build_dirs_and_other_languages(tmp_path: Path) -> None:
    (tmp_path / "Assets" / "Skill.cs").parent.mkdir(parents=True)
    (tmp_path / "Assets" / "Skill.cs").write_text(DEMO_SKILL, encoding="utf-8")
    (tmp_path / "Assets" / "notes.txt").write_text("not code", encoding="utf-8")
    (tmp_path / "obj" / "Generated.cs").parent.mkdir(parents=True)
    (tmp_path / "obj" / "Generated.cs").write_text("class G {}", encoding="utf-8")
    (tmp_path / ".git" / "Hook.cs").parent.mkdir(parents=True)
    (tmp_path / ".git" / "Hook.cs").write_text("class H {}", encoding="utf-8")

    found = [path.relative_to(tmp_path).as_posix() for path, _ in iter_repo_files(tmp_path)]

    assert found == ["Assets/Skill.cs"]
    assert parse_file(tmp_path, tmp_path / "Assets" / "Skill.cs").symbols[0].fqn == "Battle.Skill"
