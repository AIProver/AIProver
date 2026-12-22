# The programs of the computation tools (prover/compute.py), after aiprover_orchestration/cas/homotopy.jl
# of AIProver v1. It runs in the sandbox as
#     julia -e 'using ProverCompute; ProverCompute.main(ARGS)' singular SCRIPT
#     julia -e 'using ProverCompute; ProverCompute.main(ARGS)' msolve OPTION...
#     julia -e 'using ProverCompute; ProverCompute.main(ARGS)' homotopy SYSTEM SHOW MODE OUT
# where MODE is solve, certify, or decompose, and OUT is the JSON file of the full result, or empty.
# Singular and msolve come from their packages of binaries (https://github.com/JuliaBinaryWrappers), and
# the homotopy continuation from HomotopyContinuation.jl (https://www.juliahomotopycontinuation.org).
module ProverCompute

using HomotopyContinuation, LinearAlgebra, PrecompileTools, Printf, Singular_jll, msolve_jll

const ZERO_TOLERANCE = 1e-8

# JSON, written by hand: it has no infinity, so a value that is not finite is null.
number(v) = isfinite(v) ? string(Float64(v)) : "null"
complex_list(s) = "[" * join(("[$(number(real(z))),$(number(imag(z)))]" for z in s), ",") * "]"
strings(names) = "[" * join(("\"$n\"" for n in names), ",") * "]"

"""The variables, equations, and inequations of a system that compute.py wrote: the names on the first
line, then one polynomial per line, `E` or `I` and its terms `numerator denominator exponents...`
separated by semicolons."""
function read_system(path)
    lines = readlines(path)
    names = split(lines[1])
    @var x[1:length(names)]
    term(t) = (parse(BigInt, t[1]) // parse(BigInt, t[2])) * prod(x .^ parse.(Int, t[3:end]))
    polynomial(line) = sum(term(split(t)) for t in split(line[3:end], ";"); init = Expression(0))
    pick(kind) = Expression[polynomial(l) for l in lines[2:end] if l[1] == kind]
    names, x, pick('E'), pick('I')
end

"""Print the dimension and the degrees of the irreducible components of the variety of a system."""
function decompose(names, system, out)
    components = sort(collect(degrees(numerical_irreducible_decomposition(system; show_progress = false))))
    println("Numerical irreducible decomposition: $(sum(length ∘ last, components; init = 0)) components",
            isempty(components) ? "; the system has no complex solution (numerically)." : ".")
    for (dimension, sizes) in components
        println("Dimension $dimension: components of degrees $(join(sizes, ", ")).")
    end
    parts = ("{\"dimension\":$k,\"degrees\":[$(join(sizes, ","))]}" for (k, sizes) in components)
    isempty(out) || write(out, "{\"variables\":$(strings(names)),\"components\":[$(join(parts, ","))]}")
end

"""Print the isolated complex solutions of a system, at most `show` of them, real ones first, and write all of
them to `out` unless it is empty."""
function homotopy(path, show, mode, out)
    names, x, F, G = read_system(path)
    system = System(F; variables = x)
    mode == "decompose" && return decompose(names, system, out)
    result = solve(system; show_progress = false)
    paths = path_results(result)
    found = filter(is_success, paths)
    vanishes(s) = any(abs(g(x => s)) <= ZERO_TOLERANCE * (1 + norm(s, Inf))^d
                      for (g, d) in zip(G, degrees(System(G; variables = x))))
    kept = filter(p -> isempty(G) || !vanishes(solution(p)), found)
    regular = filter(!is_singular, kept)
    println("Paths tracked: $(length(paths)); at infinity: $(count(is_at_infinity, paths)); ",
            "failed: $(count(is_failed, paths)).")
    println("Finite solutions: $(length(found)), of which $(length(found) - length(kept)) make an inequation ",
            "vanish. Of the others, $(length(regular)) are nonsingular ($(count(is_real, regular)) real) and ",
            "$(length(kept) - length(regular)) singular ($(count(p -> is_real(p) && is_singular(p), kept)) real).")
    certified = ""
    if mode == "certify"
        c = certify(system, result; show_progress = false)
        println("Certified by interval arithmetic: $(ndistinct_certified(c)) distinct solutions, ",
                "$(ndistinct_real_certified(c)) of them real, including any that make an inequation vanish.")
        certified = ",\"certified\":{\"distinct\":$(ndistinct_certified(c)),\"real\":$(ndistinct_real_certified(c))}"
    end
    residual(p) = norm(system(solution(p)), Inf)
    sort!(kept; by = p -> (!is_real(p), is_singular(p), residual(p)))
    for (k, p) in enumerate(first(kept, show))
        value(v) = is_real(p) ? @sprintf("%.6g", real(v)) : @sprintf("%.6g%+.6gim", real(v), imag(v))
        coordinates = join(("$n=$(value(v))" for (n, v) in zip(names, solution(p))), ", ")
        @printf("%d. %s%s, residual %.1e, condition %.2e: %s\n", k, is_real(p) ? "real" : "complex",
                is_singular(p) ? ", singular" : "", residual(p), p.condition_jacobian, coordinates)
    end
    entry(p) = "{\"point\":$(complex_list(solution(p))),\"residual\":$(number(residual(p))),\"condition\":" *
               "$(number(p.condition_jacobian)),\"singular\":$(is_singular(p)),\"real\":$(is_real(p))," *
               "\"inequation_vanishes\":$(!isempty(G) && vanishes(solution(p)))}"
    isempty(out) || write(out, "{\"variables\":$(strings(names)),\"paths\":$(length(paths)),\"at_infinity\":" *
                               "$(count(is_at_infinity, paths)),\"failed\":$(count(is_failed, paths))," *
                               "\"solutions\":[$(join(map(entry, found), ","))]$certified}")
end

"""Run a program of a binary package with its libraries on the search path; its exit code."""
function program(executable, libraries, arguments)
    variable = Sys.isapple() ? "DYLD_FALLBACK_LIBRARY_PATH" : "LD_LIBRARY_PATH"
    run(ignorestatus(addenv(`$executable $arguments`, variable => libraries))).exitcode
end

function main(arguments)
    mode, rest = arguments[1], arguments[2:end]
    if mode == "singular"
        exit(program(Singular_jll.Singular_path, Singular_jll.LIBPATH[], ["-q", "--no-rc", rest...]))
    elseif mode == "msolve"
        exit(program(joinpath(msolve_jll.artifact_dir, "bin", "msolve"), msolve_jll.LIBPATH[], rest))
    end
    homotopy(rest[1], parse(Int, rest[2]), rest[3], get(rest, 4, ""))
end

# The calls above, compiled once at installation, so that a call starts in seconds.
@compile_workload begin
    path = tempname()
    write(path, "x y\nE 1 1 2 0;1 1 0 2;-1 1 0 0\nE 3 2 3 0;-1 1 0 1\nI 1 1 1 0\n")
    redirect_stdout(devnull) do
        homotopy(path, 2, "certify", "")
        write(path, "x y\nE 1 1 1 1\n")
        homotopy(path, 2, "decompose", "")
    end
    rm(path)
end

end
