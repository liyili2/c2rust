"""
Automated program repair for Rust (AST-level GA)

Fitness of a variant (lower is better, 0 = perfect):
    type errors found by the TypeChecker
  + variables whose final value differs from the original program, run in the Simulator
"""
import argparse
import contextlib
import io
import logging
import random
import signal

# From jMetalpy
from jmetal.operator.selection import BinaryTournamentSelection
from jmetal.util.termination_criterion import StoppingByEvaluations

# Rust AST side
from rust.visitors.Printers import RustASTPrinter
from rust.nodes.TopLevel import FunctionDefinition
from rust.modification.Constraint import Constraint, ConstraintChecker

# Evaluators (adjust these two paths if the files live elsewhere)
from rust.visitors.TypeChecker import TypeChecker
from rust.visitors.Simulator import Simulator

# Repair framework
from repair.framework.cresult import CResult
from repair.framework.rprogram import RProgram
from repair.framework.rproblem import RProblem
from repair.framework.operators import RustSwapOperator, RustReplacementOperator
from repair.framework.rmutation import RustMutation
from repair.framework.rcrossover import RustSubtreeCrossover
from repair.framework.pairchecker import SameFunction, SameNodeType, AllOf
from repair.framework.repairedga import (RepairedGeneticAlgorithm,
                                         LoggingGeneticAlgorithm,
                                         TopKSelectorGeneticAlgorithm)

logging.getLogger("jmetal").setLevel(logging.WARNING)   # hide jMetal's [DEBUG] lines

SIMULATION_TIMEOUT = 5   # seconds a variant may run in the Simulator (SIGALRM: Linux/macOS only)


class StoppingByEvaluationORFitness(StoppingByEvaluations):
    """
    Stopping by Evaluation or Fitness
    Default Target Fitness is 0
    """
    def __init__(self, max_evaluations: int, target_fitness: float = 0):
        super().__init__(max_evaluations)
        self.target_fitness = target_fitness
        self.fitness = 1000000

    def update(self, *args, **kwargs):
        self.evaluations = kwargs["EVALUATIONS"]
        self.fitness = kwargs["SOLUTIONS"].objectives[0]

    @property
    def is_met(self):
        return self.evaluations >= self.max_evaluations or self.fitness <= self.target_fitness


def _timeout_handler(signum, frame):
    raise TimeoutError("simulation timed out")


def simulate(ast):
    """Run the program in the Simulator and return its final variables as {name: comparable value}."""
    printer = RustASTPrinter()
    signal.signal(signal.SIGALRM, _timeout_handler)
    signal.alarm(SIMULATION_TIMEOUT)
    try:
        with contextlib.redirect_stdout(io.StringIO()):      # the Simulator prints while it runs
            simulator = Simulator(memory={}, stack={})
            simulator.visit(ast)
    finally:
        signal.alarm(0)
    return {name: value.accept(printer) if hasattr(value, "accept") else value
            for name, value in simulator.stack.items()}


def score(ast, reference):
    """Return (type errors, behaviour differences) of a program; (0, 0) is a perfect variant."""
    # type correctness
    checker = TypeChecker({})
    try:
        with contextlib.redirect_stdout(io.StringIO()):      # the checker prints every error it finds
            checker.visit(ast)
        type_errors = checker.error_count
    except Exception:
        type_errors = checker.error_count + 1                # the checker crashed on this variant

    # functional correctness: same final values as the original program
    try:
        final = simulate(ast)
        differences = sum(1 for name, value in reference.items() if final.get(name) != value)
    except Exception:
        differences = len(reference) + 1                     # crashed / timed out: worse than any mismatch
    return type_errors, differences


def parser_generator():
    parser = argparse.ArgumentParser(description='Rust AST Bug Repair')
    parser.add_argument('--project_path', type=str, default='Benchmarks/avl/',
                        help='PyGGI project folder (default: Benchmarks/avl/)')
    parser.add_argument('--target_file',  type=str, default='avl.rs',
                        help='Rust file inside the project folder (default: avl.rs)')
    parser.add_argument('--algorithm',    type=str, default='ga')
    parser.add_argument('--ga_class',     type=str, default='topk',
                        choices=['repaired', 'logging', 'topk'],
                        help='Repaired GA variant (default: topk)')
    parser.add_argument('--iter',         type=int, default=50,  help='max evaluations (default: 50)')
    parser.add_argument('--pop',          type=int, default=8,   help='population size, even (default: 8)')
    parser.add_argument('--mutation',     type=float, default=1, help='mutation probability (default: 1)')
    parser.add_argument('--crossover',    type=float, default=1, help='crossover probability (default: 1)')
    parser.add_argument('--pair_check',   type=str, default='function+type',
                        choices=['none', 'function', 'function+type'],
                        help='which nodes may be swapped / exchanged together')
    parser.add_argument('--targetfitness', type=float, default=0, help='Target Fitness (default: 0)')
    parser.add_argument('--seed',         type=int, default=None,
                        help='no seed -> a random one (printed)')
    args = parser.parse_args()
    if args.pop < 2 or args.pop % 2:
        parser.error("--pop must be an even number >= 2 (crossover makes 2 children per pair)")
    return args


if __name__ == "__main__":
    args = parser_generator()

    if args.seed is None:
        seed = random.randrange(2 ** 32)
        print(f"seed = {seed}")
    else:
        seed = args.seed
    rng = random.Random(seed)

    # Which pairs of nodes may be swapped (mutation) or exchanged (crossover)
    if args.pair_check == "none":
        pair_checker = None
    elif args.pair_check == "function":
        pair_checker = SameFunction()
    else:
        pair_checker = AllOf(SameFunction(), SameNodeType())

    # Eligibility: any marked expression, but only inside unsafe functions
    unsafe_functions = ConstraintChecker([
        Constraint(FunctionDefinition, "is_unsafe", True),
    ])

    # Make a Program (parses the Rust file into the AST)
    print("projpath:", args.project_path)
    config = {"target_files": [args.target_file],
              "test_command": "cargo test"}              # not run: the evaluation is replaced below
    program = RProgram(args.project_path, config=config)
    program.operators = [RustSwapOperator, RustReplacementOperator]

    # Evaluation = TypeChecker + Simulator (instead of running the test command)
    original = program.contents[args.target_file]
    reference = simulate(original)                       # the behaviour every variant has to keep
    print("original program (type errors, behaviour differences):", score(original, reference))
    program.evaluate_solution = lambda patch, test_command: CResult(
        "SUCCESS", sum(score(patch.get_ast(args.target_file), reference)))

    # Make a Problem
    problem = RProblem(program, scope_checker=unsafe_functions,
                       pair_checker=pair_checker, rng=rng)

    mutation = RustMutation(probability=args.mutation, operators=program.operators,
                            scope_checker=unsafe_functions, pair_checker=pair_checker, rng=rng)
    crossover = RustSubtreeCrossover(probability=args.crossover, scope_checker=unsafe_functions,
                                     pair_checker=pair_checker, rng=rng)

    # Choose which algorithm
    if args.algorithm == 'ga':
        GA_CLASSES = {"repaired": RepairedGeneticAlgorithm,
                      "logging": LoggingGeneticAlgorithm,
                      "topk": TopKSelectorGeneticAlgorithm}
        ga_arguments = dict(
            problem=problem,
            population_size=args.pop,
            offspring_population_size=args.pop,
            mutation=mutation,
            crossover=crossover,
            selection=BinaryTournamentSelection(),
            termination_criterion=StoppingByEvaluationORFitness(
                max_evaluations=args.iter, target_fitness=args.targetfitness))
        if args.ga_class == "topk":
            ga_arguments["k"] = max(1, args.pop // 2)   # K + offspring >= population
        algorithm = GA_CLASSES[args.ga_class](**ga_arguments)
    else:
        raise Exception('Invalid Algorithm')

    # Run the algorithm
    algorithm.run()

    best = algorithm.result() if hasattr(algorithm, "result") else algorithm.get_result()
    best = best[0] if isinstance(best, list) else best

    print("======================RESULT======================")
    print(f"{best.attributes.get('label', '?')}  fitness: {best.objectives[0]}")
    print("edits:", best.edit_list)
    print(best.get_ast(args.target_file).accept(RustASTPrinter()))
    program.remove_tmp_variant()