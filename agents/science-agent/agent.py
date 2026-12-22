from a2a.types import AgentSkill

from langchain_executor import LangChainExecutor
from shared.executor import Profile
from shared.server import run

# A chat agent written with LangChain (create_agent on LangGraph), behind the same A2A contract as
# the domain agents: the backend and the chat do not see the difference. Its system prompt lives in
# the MLflow Prompt Registry (alias @production), seeded from helm/multi-agents/files/prompts/agents.
PROFILES = {
    "science": Profile(
        prompt="science-agent",
        # search_lessons is called by the executor before each answer, not offered to the model
        tools=["compute_reaction_barrier", "propose_lesson", "search_lessons"],
        tags={"domain": "science", "framework": "langgraph"},
    ),
}

SKILLS = [
    AgentSkill(
        id="reaction-barrier",
        name="Reaction Barrier",
        description="Compute the energy barrier of a reaction with the AIMNet2-rxn chemistry model (CPU), "
                    "compare it to the published values, and learn from a failed method.",
        tags=["science", "chemistry", "aimnet2", "langgraph", "profile:science"],
        examples=[
            "Calcule la barrière de HCN vers HNC avec la méthode NEB.",
            "Quelle est la barrière de HCN vers HNC ?",
            "Compute the HCN to HNC barrier with the scan method",
        ],
    ),
]

if __name__ == "__main__":
    run(
        name="Science Agent",
        description="Chat agent written with LangChain / LangGraph: computes reaction barriers with the AIMNet2 "
                    "model served by OpenShift AI, keeps its sessions in PostgreSQL and the lessons a person "
                    "validated in a long-term memory.",
        profiles=PROFILES,
        skills=SKILLS,
        executor_class=LangChainExecutor,
    )
