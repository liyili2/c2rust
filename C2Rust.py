"""
Automated program repair for Rust (AST-level GA)

Fitness of a variant (lower is better, 0 = perfect), computed like QProgram.compute_fitness:
    F(p) = T(p) + S(p)
    T(p)  functional score: the variant is run in the Simulator and compared with the original
          program; the share of the original's final variable values it no longer reproduces (0..200)
    S(p)  type score: errors found by the TypeChecker
"""
import argparse
import contextlib
import io
import logging
import random
import sys
import time

# From jMetalpy
from jmetal.operator.selection import BinaryTournamentSelection
from jmetal.util.termination_criterion import StoppingByEvaluations

# Rust AST side
from rust.visitors.Printers import RustASTPrinter
from rust.nodes.TopLevel import FunctionDefinition
from rust.modification.Constraint import Constraint, ConstraintChecker

# Evaluators (adjust these two paths if the files live elsewhere)
from rust.visitors.TypeChecker import TypeChecker
from rust.visitors.Simulators import Simulator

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

SIMULATION_TIMEOUT = 5   # seconds a variant may run in the Simulator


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


def simulate(ast):
    """Run the program in the Simulator and return its final variables as {name: comparable value}."""
    new_printer = RustASTPrinter()
    deadline = time.time() + SIMULATION_TIMEOUT

    def stop_when_too_slow(frame, event, arg):               # called on every executed line
        if time.time() > deadline:
            raise TimeoutError("simulation timed out")
        return stop_when_too_slow

    sys.settrace(stop_when_too_slow)
    try:
        with contextlib.redirect_stdout(io.StringIO()):      # the Simulator prints while it runs
            simulator = Simulator(memory={}, stack={})
            simulator.visit(ast)
    finally:
        sys.settrace(None)
    return {name: value.accept(new_printer) if hasattr(value, "accept") else value
            for name, value in simulator.stack.items()}


class RustProgram(RProgram):
    """
    RProgram that evaluates a patch like QProgram does, but with the Simulator (functional
    correctness) and the TypeChecker (type correctness) instead of test commands.
    """
    MAX_TEST_SCORE = 200     # T(p) is scaled to 0..200, as in QProgram
    SUP_WEIGHT = 1.0         # weight of the type errors in S(p)

    def __init__(self, project_path, config):
        super().__init__(project_path, config=config)
        self.target = config["target_files"][0]

        # The behaviour every variant has to keep: the final variables of the original program
        self.reference = {}
        try:
            self.reference = simulate(self.contents[self.target])
        except Exception as e:
            print(f"WARNING: the Simulator cannot run the original program: {e!r}")
        if not self.reference:
            print("WARNING: no reference behaviour (Simulator crashed, or the program has no main / "
                  "variables): every variant will get the status NO_OUTPUT")

    def run_functional_test(self, ast):
        """Functional 'test': (failed, total) = original variables whose final value changed.
        None if the Simulator crashed or timed out (no usable output)."""
        try:
            final = simulate(ast)
        except Exception:
            return None
        failed = sum(1 for name, value in self.reference.items() if final.get(name) != value)
        return failed, len(self.reference)

    def run_type_check(self, ast):
        """Type 'sup' output: the number of type errors. None if the TypeChecker crashed."""
        checker = TypeChecker({})
        try:
            with contextlib.redirect_stdout(io.StringIO()):  # the checker prints every error it finds
                checker.visit(ast)
        except Exception:
            return None
        return checker.error_count

    def compute_fitness(self, result, test_output, sup_output):
        result.test_score = 0
        result.sup_score = 0
        result.fitness = 0

        if not self.reference:                               # nothing to compare the variant with
            result.status = 'NO_OUTPUT'
            result.fitness = 1000000
        elif test_output is None or sup_output is None:      # an evaluator crashed / timed out
            result.status = 'PARSE_ERROR'
            result.fitness = 1000000
        else:
            failed, total = test_output
            result.test_score = failed / total * self.MAX_TEST_SCORE      # T(p)
            result.sup_score = sup_output * self.SUP_WEIGHT               # S(p)
            result.status = 'SUCCESS'
            result.fitness = result.test_score + result.sup_score         # F(p) = T(p) + S(p)

        print(f"Status: {result.status}  T(p): {result.test_score}  "
              f"S(p): {result.sup_score}  F(p): {result.fitness}")
        return result

    def evaluate_solution(self, patch, test_command, sup_command=None):
        """
        Evaluate a patch: run the functional test (Simulator) and the type check (TypeChecker)
        on its AST, then compute the fitness. The commands are unused, kept for the interface.
        """
        try:
            ast = patch.get_ast(self.target)
            test_output = self.run_functional_test(ast)
            sup_output = self.run_type_check(ast)

            result = CResult('SUCCESS', None)
            self.compute_fitness(result, test_output, sup_output)
        except Exception as e:
            result = CResult('SUCCESS', 100000)
            result.test_score = -1
            result.sup_score = -1
            result.stdout = str(e)

        return result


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
              "test_command": "cargo test"}              # not run: RustProgram evaluates with Simulator + TypeChecker
    program = RustProgram(args.project_path, config=config)
    program.operators = [RustSwapOperator, RustReplacementOperator]

    # How the original program scores (None = that evaluator crashed on it)
    original = program.contents[args.target_file]
    print("original program: functional (failed, total) =", program.run_functional_test(original),
          "| type errors =", program.run_type_check(original))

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