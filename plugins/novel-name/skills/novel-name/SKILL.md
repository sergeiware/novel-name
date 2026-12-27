---
name: novel-name
description: Generate and verify creative names with nn, then use togi to evaluate generator changes against a fixed regression suite.
disable-model-invocation: true
---

# Creative naming

1. Write an abstract frame for the job. Include a short `mechanism`, `roots` for the idea,
   a `tone_profile` such as `organic_grounded`, and any `banned_surface_domains`.
2. Initialize a project with `nn init -p my-tool --profile oss-creative`. Generate with
   `nn generate -p my-tool --frame-file frame.yaml --generators creative_riffer,phonosemantic_coiner`.
   Ask what each candidate evokes and which source or sound supports that reading.
3. Check promising names with `nn quality --name NAME --suite EXISTING,OTHER --json`. Read the
   flags and try saying each name out loud. Run `nn verify` for registry collisions and
   `nn dictation` for spelling recovery, then export with `nn export --format review-md
   --require-reasoning`. Have a second reader check that explanations tie back to the frame
   and that source meanings are accurate before sharing the shortlist. Record human verdicts
   with `nn review`.
4. When a decision reveals a recurring failure, record it as a regression and run
   `nn eval-suite` before and after changing the generator. Keep the held-out anchors fixed
   while trying a fix. Use `togi validate --config evals/togi.toml` to check the case setup.
   Run draft cases with `togi run --config evals/togi.toml --suite creative --draft`.
   After independent case admission, run the baseline and candidate commits through togi
   and use `togi compare` to decide whether the change keeps the gains.
