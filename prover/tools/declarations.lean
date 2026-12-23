/-
The declarations of Lean's core, Batteries, and Mathlib, one JSON object per line with the name, module, kind,
type, and docstring, for the keyword index of `search.py`. Adapted from aiprover_orchestration/search/
extract_declarations.lean of AIProver v1.

  DECLARATIONS=<output file> lake env lean declarations.lean
-/
import Mathlib

open Lean Elab Command Meta

def kindOf : ConstantInfo → Option String
  | .thmInfo _ => "theorem"
  | .defnInfo _ => "definition"
  | .inductInfo _ => "inductive"
  | .axiomInfo _ => "axiom"
  | .opaqueInfo _ => "opaque"
  | _ => none

#eval show CommandElabM Unit from do
  let out ← IO.FS.Handle.mk (← IO.getEnv "DECLARATIONS").get! .write
  let env ← getEnv
  for (name, info) in env.constants.map₁.toList do
    let some kind := kindOf info | continue
    if name.isInternalDetail || isPrivateName name || isAuxRecursor env name || isNoConfusion env name then continue
    let some index := env.getModuleIdxFor? name | continue
    let module := env.header.moduleNames[index.toNat]!
    unless [`Init, `Batteries, `Mathlib].any (·.isPrefixOf module) do continue
    let type ← liftTermElabM do return toString (← ppExpr info.type)
    out.putStrLn <| Json.compress <| Json.mkObj [
      ("name", toJson name.toString), ("module", toJson module.toString), ("kind", toJson kind),
      ("type", toJson type), ("doc", toJson ((← findDocString? env name).getD ""))]
