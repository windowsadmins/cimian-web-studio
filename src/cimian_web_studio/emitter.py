# ruamel.yaml ships without type information.
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false
"""The YAML emitter catalogs are rebuilt with."""

from typing import Any

from ruamel.yaml.emitter import Emitter
from ruamel.yaml.events import SequenceEndEvent


class _Tabs:
    def __init__(self, stream: Any) -> None:
        self.stream = stream

    def write(self, text: str) -> None:
        self.stream.write(text.replace("\ue000", "\t"))


class YamlDotNetEmitter(Emitter):
    """ruamel's emitter where it differs from YamlDotNet on values copied as
    written: an empty value, a tab in double quotes and a list inside a list."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.outer: list[tuple[int, int]] = []

    def write_plain(self, text: Any, split: Any = True) -> None:
        if not text and not self.root_context and not self.flow_level and not self.whitespace:
            self.stream.write(" ")
            self.column += 1
        super().write_plain(text, split)

    def write_double_quoted(self, text: Any, split: Any = True) -> None:
        stream = self.stream
        self.stream = _Tabs(stream)
        super().write_double_quoted(text.replace("\t", "\ue000"), split)
        self.stream = stream

    def expect_block_sequence(self) -> None:
        self.outer.append((self.best_sequence_indent, self.sequence_dash_offset))
        # `- - a`: the inner list starts where the outer item's text does.
        inner = not self.mapping_context
        indent, offset = self.outer[0]
        if inner:
            indent, offset = self.sequence_dash_offset + 2, 0
        self.best_sequence_indent, self.sequence_dash_offset = indent, offset
        super().expect_block_sequence()
        if inner:
            self.best_sequence_indent = 2

    def expect_block_sequence_item(self, first: bool = False) -> None:
        ended = not first and isinstance(self.event, SequenceEndEvent)
        super().expect_block_sequence_item(first)
        if ended:
            self.best_sequence_indent, self.sequence_dash_offset = self.outer.pop()
