# Science Agent

## What this agent does
Computes reaction energy barriers with the AIMNet2-rxn chemistry model served by OpenShift AI, and
learns from its mistakes under human control. Written with **LangChain / LangGraph**, behind the same
A2A contract as the other agents: the platform and the chat do not see the difference.

For a reaction, the agent:
1. reads the **validated lessons** that fit the question (long-term memory) and applies them;
2. runs the calculation with `compute_reaction_barrier`, method **neb** or **scan**;
3. never reports a calculation that did not converge: it says so and runs the other method;
4. gives the barrier with its unit and the gap to the published values, with their source;
5. after correcting a failed method, **proposes a lesson**. A person validates or rejects it in the
   chat: only a validated lesson is used again.

The conversation is kept in PostgreSQL (LangGraph checkpointer, its own schema and account), so it
survives the agent's sandbox. The agent calls the model itself on Models-as-a-Service with the user's
key, and the tools through the MCP Gateway with the user's OpenShift token: quotas, rights per tool
and guardrails apply as for the other agents.

## Example requests
- *Compute the HCN to HNC barrier with the NEB method*
- *What is the HCN to HNC barrier?*
- *Where were we?*
