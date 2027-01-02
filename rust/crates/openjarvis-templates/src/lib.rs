//! OpenJarvis Templates — pre-configured agent templates loaded from TOML.

use serde::{Deserialize, Serialize};

/// A pre-configured agent template with system prompt, tool set, and behavioural parameters.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AgentTemplate {
    pub name: String,
    pub description: String,
    pub system_prompt: String,
    pub agent_type: String,
    #[serde(default)]
    pub tools: Vec<String>,
    #[serde(default = "default_max_turns")]
    pub max_turns: usize,
    #[serde(default = "default_temperature")]
    pub temperature: f64,
}

fn default_max_turns() -> usize {
    10
}

fn default_temperature() -> f64 {
    0.7
}

/// Parse a TOML string into an `AgentTemplate`.
#[derive(Deserialize)]
struct SectionedTemplate {
    template: TemplateMetadata,
    #[serde(default)]
    agent: AgentConfig,
}

#[derive(Deserialize)]
struct TemplateMetadata {
    name: String,
    #[serde(default)]
    description: String,
}

#[derive(Deserialize)]
struct AgentConfig {
    #[serde(rename = "type", default = "default_agent_type")]
    agent_type: String,
    #[serde(default)]
    system_prompt: String,
    #[serde(default)]
    tools: Vec<String>,
    #[serde(default = "default_max_turns")]
    max_turns: usize,
    #[serde(default = "default_temperature")]
    temperature: f64,
}

impl Default for AgentConfig {
    fn default() -> Self {
        Self {
            agent_type: default_agent_type(),
            system_prompt: String::new(),
            tools: Vec::new(),
            max_turns: default_max_turns(),
            temperature: default_temperature(),
        }
    }
}

fn default_agent_type() -> String {
    "simple".to_string()
}

pub fn load_template(toml_str: &str) -> Result<AgentTemplate, String> {
    if let Ok(template) = toml::from_str::<AgentTemplate>(toml_str) {
        return Ok(template);
    }

    let sections: SectionedTemplate =
        toml::from_str(toml_str).map_err(|e| format!("Failed to parse template TOML: {e}"))?;

    Ok(AgentTemplate {
        name: sections.template.name,
        description: sections.template.description,
        system_prompt: sections.agent.system_prompt,
        agent_type: sections.agent.agent_type,
        tools: sections.agent.tools,
        max_turns: sections.agent.max_turns,
        temperature: sections.agent.temperature,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    const TEMPLATE_TOML: &str = r#"
name = "code-reviewer"
description = "Reviews code for quality, bugs, and style"
system_prompt = "You are a senior code reviewer. Analyze code for bugs, style issues, and improvements."
agent_type = "native_react"
tools = ["file_read", "code_interpreter"]
max_turns = 5
temperature = 0.3
"#;

    #[test]
    fn test_load_template() {
        let tpl = load_template(TEMPLATE_TOML).expect("should parse");
        assert_eq!(tpl.name, "code-reviewer");
        assert_eq!(tpl.agent_type, "native_react");
        assert_eq!(tpl.tools.len(), 2);
        assert_eq!(tpl.max_turns, 5);
        assert!((tpl.temperature - 0.3).abs() < f64::EPSILON);
    }

    #[test]
    fn test_defaults() {
        let toml_str = r#"
name = "minimal"
description = "A minimal template"
system_prompt = "You are a helpful assistant."
agent_type = "simple"
"#;
        let tpl = load_template(toml_str).expect("should parse");
        assert_eq!(tpl.max_turns, 10);
        assert!((tpl.temperature - 0.7).abs() < f64::EPSILON);
        assert!(tpl.tools.is_empty());
    }

    #[test]
    fn test_serde_roundtrip() {
        let tpl = load_template(TEMPLATE_TOML).unwrap();
        let json = serde_json::to_string(&tpl).unwrap();
        let back: AgentTemplate = serde_json::from_str(&json).unwrap();
        assert_eq!(back.name, tpl.name);
        assert_eq!(back.tools, tpl.tools);
    }

    #[test]
    fn test_load_template_without_agent_section() {
        let tpl = load_template("[template]\nname = \"minimal\"\n").unwrap();
        assert_eq!(tpl.agent_type, "simple");
        assert_eq!(tpl.max_turns, 10);
        assert_eq!(tpl.temperature, 0.7);
    }

    #[test]
    fn test_load_shipped_template() {
        let tpl = load_template(include_str!(
            "../../../../src/openjarvis/templates/data/code-reviewer.toml"
        ))
        .expect("shipped template should parse");
        assert_eq!(tpl.name, "code-reviewer");
        assert_eq!(tpl.agent_type, "native_react");
    }

    #[test]
    fn test_load_all_shipped_templates() {
        let data_dir = concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../../../src/openjarvis/templates/data"
        );
        let mut paths: Vec<_> = std::fs::read_dir(data_dir)
            .unwrap()
            .map(|entry| entry.unwrap().path())
            .filter(|path| path.extension().and_then(|ext| ext.to_str()) == Some("toml"))
            .collect();
        paths.sort();

        assert_eq!(paths.len(), 16, "unexpected number of shipped templates");

        for path in paths {
            let contents = std::fs::read_to_string(&path).unwrap();
            load_template(&contents).unwrap_or_else(|err| panic!("{}: {err}", path.display()));
        }
    }
}
