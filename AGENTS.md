# Project agent instructions

Read BIOLOGICAL_RESEARCH_AUTHENTICATION_FRAMEWORK.md before delegation or specialist access.
User requires gpt-6.1-sol at medium reasoning for workers and fork_turns="none".
Never send full conversation context to Rosalind. No nested delegation or automatic model escalation.
Use one worker at a time by default. Stop launch retries on credit exhaustion.
No hard billing limit is available in the native spawn tool; never describe a prompt word limit as a hard token cap.
Preserve current artifacts; finish and verify incomplete tasks instead of repeating research.

Use the durable user Miniforge environment at `/maps/projects/caeg/people/gfx654/miniforge3/envs/qmodel` (`mamba activate qmodel`). Do not create continuing project environments in `/tmp`. Preserve active jobs during environment migration. User permits up to 40 CPU threads for regional modelling.

## Angkor Wat monsoon scenarios

Read [the implementation and run record](knowledge/Monsoon%20rainfall/IMPLEMENTATION.md) before resuming monsoon work. The approved order is the four matched 60 mm cases first, then the 2004, 2013, and 2020 historical forcing and replay cases. Use clearly labeled estimates and sensitivities for missing field inputs. Compare rainfall duration without changing the existing moat geometry, inlet forcing, or outfall assumptions within the controlled matrix.

Use the existing A100 environment and Slurm for the 2 m domain. Preserve the earlier one-hour cases and published dashboard results. Update the run record with job IDs, verified outputs, outstanding data gaps, and any assumptions changed by field evidence. Publish only verified outputs. Keep wet duration, tagged-water turnover, and evaporation/infiltration budgets distinct.

The main dashboard on port 9090 shows progress and verified products under Monsoon scenarios. The historical rainfall package distinguishes the local rain footprint from the candidate contributing area at A. Verify source resolution and physical connectivity before using a gridded substitute or the coarse catchment to infer flow magnitude. Retain precipitation from the selected source through the 72-hour historical follow-up.
