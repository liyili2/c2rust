import sys
import os
import copy

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from antlr4 import CommonTokenStream, InputStream
from rust.parser.RustLexer import RustLexer
from rust.parser.RustParser import RustParser
from rust.commons.RustASTTransformer import RustASTTransformer
from rust.nodes.TopLevel import *
from rust.nodes.Func import *
from rust.visitors.Simulators import Simulator
from rust.visitors.TypeChecker import TypeChecker


def pretty_print_ast(node, indent=0, visited=None):
    if visited is None:
        visited = set()

    lines = []
    prefix = ' ' * indent

    if isinstance(node, (str, int, float, bool, type(None))):
        return f"{prefix}{repr(node)}"

    node_id = id(node)
    if node_id in visited:
        return f"{prefix}<Cycle: {type(node).__name__}>"

    visited.add(node_id)

    if isinstance(node, list):
        for n in node:
            lines.append(pretty_print_ast(n, indent, visited))
    elif hasattr(node, '__dict__'):
        lines.append(f"{prefix}{type(node).__name__}:")
        for attr, value in vars(node).items():
            if attr == "parent":
                continue
            lines.append(f"{prefix}  {attr}:")
            lines.append(pretty_print_ast(value, indent + 4, visited))
    else:
        lines.append(f"{prefix}{repr(node)}")

    return '\n'.join(lines)


def setParents(node, parent=None, top_level_prog=None):
    if not isinstance(node, ASTNode):
        return
    if isinstance(node, Program):
        top_level_prog = node
    if isinstance(node, FunctionDefinition) and isinstance(parent, InterfaceDef):
        node.parent = parent
    elif isinstance(node, TopLevel) and top_level_prog:
        node.parent = top_level_prog
    elif parent is not None:
        node.parent = parent
    for attr, value in vars(node).items():
        if attr == "parent":
            continue
        if isinstance(value, list):
            for item in value:
                setParents(item, node, top_level_prog)
        elif isinstance(value, ASTNode):
            setParents(value, node, top_level_prog)


# file_path = "./Benchmarks/avl/avl_test.rs"
file_path = "C:/Users/aqwan/Documents/GitHub/c2rust/Benchmarks/avl/avl_test.rs"

with open(file_path, "r", encoding="utf-8") as f:
    rust_code = f.read()

print("Tokenizing:")
lexer = RustLexer(InputStream(rust_code))
tokens = CommonTokenStream(lexer)

print("Parsing:")
parser = RustParser(tokens)

print("running program")
tree = parser.program()

print("Transforming:")
transformer = RustASTTransformer()
ast = transformer.visit(tree)
setParents(ast)
# checker = TypeChecker()

# checker.visit(ast)

heap = dict()
stack = dict()
# print("Running Preprocessor:")
# preprocessor = Preprocessor()
# preprocessor.visit(ast)  # Program
# print(preprocessor.stack)
# print(preprocessor.funMap)

print("Running simulator:")
with open(file_path, "r", encoding="utf-8") as f:
    rust_code_main = f.read()

# add the main function in to the avl.rs file, then add a couple test cases to assess if the output is right.

simulator = Simulator(memory=heap, stack=stack)
# This has caused simulator get decoupled somehow from the type checker
simulator.visit(ast)

print(simulator.get_val_address())

print(simulator.get_state())

print(simulator.get_funcs())

# print(simulator.stack.get("a"))

# print("Type Error Count : ", checker.error_count)
# print(simulator.get_state())
# print(simulator.get_val_address())
# print(simulator.funMap)

print("Pretty AST:")

pretty = pretty_print_ast(ast)
# print(pretty)
with open("ast_test_sim_output.txt", "w", encoding="utf-8") as f:
    f.write(pretty)

score = 0
# Tests?
assert (simulator.stack.get("a") == 1000)
score += 1

valid_funcs = ["printf", "malloc", "free", "height", "max", "newNode", "rightRotate", "leftRotate", "getBalance",
               "insert", "minValueNode", "preOrder", "main_0", "main"]

for func_name in simulator.get_funcs().keys():
    assert (func_name in valid_funcs), f"Function name not in list: {func_name}"
score += 1

# total number of tests, and the number of passed tests
