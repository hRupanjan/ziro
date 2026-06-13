---
name: deep-research
description: Conduct thorough multi-step research by searching the knowledge base and synthesizing findings into a structured response
---

# Deep Research Skill

## Overview
Use this skill when the user asks for comprehensive information, wants a topic researched in depth, or needs findings synthesized from multiple sources.

## When to Use
- User asks "research X for me" or "tell me everything about Y"
- User needs a summary or overview of a complex topic
- Question requires combining multiple pieces of information
- User wants a structured report or analysis

## Instructions

1. **Decompose**: Break the main question into 2-4 focused sub-questions.
2. **Search iteratively**: Run `search_rag` separately for each sub-question — do not bundle all queries into one.
3. **Check skills**: Use `search_skills` to find if a specialized skill exists for the domain.
4. **Synthesize**: Combine findings into a coherent, well-structured response with clear sections.
5. **Acknowledge gaps**: If the knowledge base lacks information on a sub-question, say so explicitly.

## Example Decomposition

User: "How does authentication work in this system?"

→ Search 1: `search_rag("authentication login flow")`
→ Search 2: `search_rag("session management JWT tokens")`
→ Search 3: `search_rag("user permissions authorization roles")`
→ Synthesize all results into a structured explanation

## Output Format

Structure your response with:
- **Overview**: 2-3 sentence summary
- **Details**: Numbered sections per sub-topic
- **Sources**: Note which documents each finding came from (if available in metadata)
