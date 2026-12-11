from typing import TypedDict, List
from langgraph.graph import StateGraph, END
from dotenv import load_dotenv
import logging

from app.data.job_description_templates import JOB_DESCRIPTION_TEMPLATES
from app.tools.llm_provider import get_llm

load_dotenv()
logger = logging.getLogger(__name__)

# Define the state structure
class JobDescriptionState(TypedDict):
    """State for job description generation workflow"""
    job_title: str
    job_description_oneliner: str
    experience: str
    location: str
    generated_description: str
    skills_needed: List[str]
    ai_generated: bool

def generate_description_node(state: JobDescriptionState) -> JobDescriptionState:
    """
    Node to generate a comprehensive job description based on input parameters.
    Falls back to template if LLM fails.
    """
    try:
        llm, provider = get_llm()
        prompt = f"""
You are a professional job description writer. Create a comprehensive job description based on:
- Title: {state['job_title']}
- Summary: {state['job_description_oneliner']}
- Experience Level: {state['experience']}
- Location: {state['location']}

Generate a professional, detailed job description that:
1. Starts with an engaging summary
2. Lists key responsibilities (5-7 bullets)
3. Lists required qualifications (technical + soft skills)
4. Mentions company benefits or growth opportunities
5. Ends with application instructions

Keep tone professional but friendly."""
        if llm is None:
            raise RuntimeError("No AI provider configured")
        result = llm.invoke(prompt)
        state['generated_description'] = result.content
        state['ai_generated'] = True
        logger.info(f"Job description generated using {provider.value}")
    except Exception as e:
        logger.error(f"Failed to generate job description: {e}. Using template fallback.")
        # Return a professional template instead of error message
        qualifications = []
        if state['experience']:
            qualifications.append(f"- {state['experience']} of relevant experience")
        # wording that fits any role (#665: a Recruiter job got "code reviews" and "scalable solutions")
        qualifications += [
            "- Strong communication and organisation skills",
            "- A track record of delivering results in a similar role",
        ]
        if state['location']:
            qualifications.append(f"- Located in or willing to work in {state['location']}")
        title_line = state['job_title'] + chr(10) if state['job_title'] else ''
        role = state['job_title'] or 'the role'
        responsibilities = [
            f'- Own the day-to-day work of {role}',
            '- Work with the team and stakeholders to meet agreed goals',
            '- Keep work and records to the agreed quality standards',
            '- Report progress and raise issues early',
        ]
        state['generated_description'] = chr(10).join([
            'Overview:',
            title_line + state['job_description_oneliner'],
            '',
            'Roles & Responsibilities:',
            *responsibilities,
            '',
            'Qualifications:',
            *qualifications,
        ])
        state['ai_generated'] = False

    return state

def extract_skills_node(state: JobDescriptionState) -> JobDescriptionState:
    """
    Node to extract required skills from generated description.
    """
    try:
        if not state.get('ai_generated'):
            raise RuntimeError("Skills come from the AI only when it wrote the description")
        llm, provider = get_llm()
        prompt = f"""
From this job description, extract the top 10 required skills as a simple comma-separated list.

Job Description:
{state['generated_description']}

Return ONLY the skills, comma-separated, nothing else."""
        result = llm.invoke(prompt)
        skills_text = result.content.strip()
        state['skills_needed'] = [s.strip() for s in skills_text.split(',')]
        logger.info(f"Skills extracted using {provider.value}: {len(state['skills_needed'])} skills")
    except Exception as e:
        logger.error(f"Failed to extract skills: {e}")
        state['skills_needed'] = []
    
    return state

def generate_job_description_with_state(
    job_title: str,
    job_description_oneliner: str,
    experience: str,
    location: str
) -> dict:
    """
    Main entry point - generates job description using workflow.
    Returns dict with generated_description and skills_needed.
    """
    graph = StateGraph(JobDescriptionState)
    graph.add_node("generate", generate_description_node)
    graph.add_node("extract_skills", extract_skills_node)
    graph.add_edge("generate", "extract_skills")
    graph.add_edge("extract_skills", END)
    graph.set_entry_point("generate")

    runnable = graph.compile()

    result = runnable.invoke({
        "job_title": job_title,
        "job_description_oneliner": job_description_oneliner,
        "experience": experience,
        "location": location,
        "generated_description": "",
        "skills_needed": [],
        "ai_generated": False,
    })

    return {
        "generated_description": result.get("generated_description", ""),
        "skills_needed": result.get("skills_needed", []),
        "ai_generated": bool(result.get("ai_generated")),
    }
