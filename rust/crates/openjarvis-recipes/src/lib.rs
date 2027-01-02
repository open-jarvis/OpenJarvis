//! OpenJarvis Recipes — composable TOML configs that wire all five primitives.

use serde::{Deserialize, Serialize};
use std::collections::HashMap;

/// A composable recipe that configures the full OpenJarvis stack.
///
/// Mirrors the Python `Recipe` dataclass — every field beyond `name` is optional
/// so that a recipe can specify only the axes it cares about.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Recipe {
    pub name: String,
    #[serde(default)]
    pub description: Option<String>,
    #[serde(default)]
    pub version: Option<String>,
    #[serde(default)]
    pub kind: Option<String>,

    // Intelligence
    #[serde(default)]
    pub model: Option<String>,
    #[serde(default)]
    pub quantization: Option<String>,
    #[serde(default)]
    pub provider: Option<String>,

    // Engine
    #[serde(default)]
    pub engine_key: Option<String>,

    // Agent
    #[serde(default)]
    pub agent_type: Option<String>,
    #[serde(default)]
    pub max_turns: Option<usize>,
    #[serde(default)]
    pub temperature: Option<f64>,
    #[serde(default)]
    pub max_tokens: Option<usize>,
    #[serde(default)]
    pub tools: Option<Vec<String>>,
    #[serde(default)]
    pub system_prompt: Option<String>,

    // Learning / routing
    #[serde(default)]
    pub routing_policy: Option<String>,
    #[serde(default)]
    pub agent_policy: Option<String>,

    // Eval
    #[serde(default)]
    pub eval_suites: Option<Vec<String>>,
    #[serde(default)]
    pub eval_benchmarks: Option<Vec<String>>,

    // Scheduling / operator
    #[serde(default)]
    pub schedule_type: Option<String>,
    #[serde(default)]
    pub schedule_value: Option<String>,
    #[serde(default)]
    pub channels: Option<Vec<String>>,

    // Security
    #[serde(default)]
    pub required_capabilities: Option<Vec<String>>,

    /// Raw TOML table preserved for forward-compat / custom keys.
    #[serde(flatten)]
    pub raw: HashMap<String, serde_json::Value>,
}

impl Recipe {
    /// Convert the recipe into builder kwargs (non-None fields only).
    pub fn to_builder_kwargs(&self) -> HashMap<String, serde_json::Value> {
        let mut map = HashMap::new();

        map.insert("name".into(), serde_json::Value::String(self.name.clone()));

        macro_rules! insert_opt {
            ($field:ident) => {
                if let Some(ref v) = self.$field {
                    if let Ok(val) = serde_json::to_value(v) {
                        map.insert(stringify!($field).to_string(), val);
                    }
                }
            };
        }

        insert_opt!(description);
        insert_opt!(version);
        insert_opt!(kind);
        insert_opt!(model);
        insert_opt!(quantization);
        insert_opt!(provider);
        insert_opt!(engine_key);
        insert_opt!(agent_type);
        insert_opt!(max_turns);
        insert_opt!(temperature);
        insert_opt!(max_tokens);
        insert_opt!(tools);
        insert_opt!(system_prompt);
        insert_opt!(routing_policy);
        insert_opt!(agent_policy);
        insert_opt!(eval_suites);
        insert_opt!(eval_benchmarks);
        insert_opt!(schedule_type);
        insert_opt!(schedule_value);
        insert_opt!(channels);
        insert_opt!(required_capabilities);

        for (k, v) in &self.raw {
            map.entry(k.clone()).or_insert_with(|| v.clone());
        }

        map
    }
}

/// Parse a TOML string into a `Recipe`.
pub fn load_recipe(toml_str: &str) -> Result<Recipe, String> {
    let value: toml::Value =
        toml::from_str(toml_str).map_err(|e| format!("Failed to parse recipe TOML: {e}"))?;

    // Keep supporting existing flat recipe files.
    if value.get("recipe").is_none() {
        return value
            .try_into()
            .map_err(|e| format!("Failed to parse recipe TOML: {e}"));
    }

    let section = |name: &str| value.get(name).and_then(toml::Value::as_table);
    let recipe = section("recipe");
    let intelligence = section("intelligence");
    let engine = section("engine");
    let agent = section("agent");
    let learning = section("learning");
    let eval = section("eval");
    let schedule = section("schedule");
    let channels = section("channels");

    let string = |table: Option<&toml::map::Map<String, toml::Value>>, key: &str| {
        table
            .and_then(|t| t.get(key))
            .and_then(toml::Value::as_str)
            .map(str::to_owned)
    };
    let strings = |table: Option<&toml::map::Map<String, toml::Value>>,
                   key: &str|
     -> Result<Option<Vec<String>>, String> {
        match table.and_then(|t| t.get(key)) {
            None => Ok(None),
            Some(toml::Value::Array(values)) => values
                .iter()
                .enumerate()
                .map(|(index, value)| {
                    value.as_str().map(str::to_owned).ok_or_else(|| {
                        format!("Failed to parse recipe TOML: {key}[{index}] must be a string")
                    })
                })
                .collect::<Result<Vec<_>, _>>()
                .map(Some),
            Some(_) => Err(format!(
                "Failed to parse recipe TOML: {key} must be an array of strings"
            )),
        }
    };

    let name = string(recipe, "name")
        .ok_or_else(|| "Failed to parse recipe TOML: missing recipe.name".to_string())?;
    let mut kind = string(recipe, "kind").unwrap_or_else(|| "discrete".into());
    if schedule.is_some() && kind == "discrete" {
        kind = "operator".into();
    }

    let raw = value
        .as_table()
        .unwrap()
        .iter()
        .map(|(k, v)| {
            (
                k.clone(),
                serde_json::to_value(v).unwrap_or(serde_json::Value::Null),
            )
        })
        .collect();

    Ok(Recipe {
        name,
        description: string(recipe, "description"),
        version: string(recipe, "version").or_else(|| Some("0.1.0".into())),
        kind: Some(kind),
        model: string(intelligence, "model"),
        quantization: string(intelligence, "quantization"),
        provider: string(intelligence, "provider").or_else(|| string(engine, "provider")),
        engine_key: string(engine, "key"),
        agent_type: string(agent, "type"),
        max_turns: agent
            .and_then(|t| t.get("max_turns"))
            .and_then(toml::Value::as_integer)
            .map(|v| v as usize),
        temperature: agent
            .and_then(|t| t.get("temperature"))
            .and_then(toml::Value::as_float),
        max_tokens: agent
            .and_then(|t| t.get("max_tokens"))
            .and_then(toml::Value::as_integer)
            .map(|v| v as usize),
        tools: strings(agent, "tools")?,
        system_prompt: string(agent, "system_prompt"),
        routing_policy: string(learning, "routing"),
        agent_policy: string(learning, "agent"),
        eval_suites: strings(eval, "suites")?,
        eval_benchmarks: strings(eval, "benchmarks")?,
        schedule_type: string(schedule, "type"),
        schedule_value: schedule.and_then(|t| t.get("value")).map(|v| match v {
            toml::Value::String(s) => s.clone(),
            other => other.to_string(),
        }),
        channels: strings(channels, "output")?,
        required_capabilities: strings(recipe, "required_capabilities")?,
        raw,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    const RECIPE_TOML: &str = r#"
name = "coding_assistant"
description = "A coding-focused assistant"
version = "0.1.0"
kind = "assistant"
model = "qwen3:8b"
engine_key = "ollama"
agent_type = "native_react"
max_turns = 10
temperature = 0.7
tools = ["calculator", "code_interpreter", "file_read"]
routing_policy = "heuristic"
"#;

    #[test]
    fn test_load_recipe() {
        let recipe = load_recipe(RECIPE_TOML).expect("should parse");
        assert_eq!(recipe.name, "coding_assistant");
        assert_eq!(recipe.model.as_deref(), Some("qwen3:8b"));
        assert_eq!(recipe.engine_key.as_deref(), Some("ollama"));
        assert_eq!(recipe.agent_type.as_deref(), Some("native_react"));
        assert_eq!(recipe.max_turns, Some(10));
        assert_eq!(recipe.tools.as_ref().map(|t| t.len()), Some(3));
    }

    #[test]
    fn test_to_builder_kwargs() {
        let recipe = load_recipe(RECIPE_TOML).unwrap();
        let kwargs = recipe.to_builder_kwargs();
        assert_eq!(
            kwargs["name"],
            serde_json::Value::String("coding_assistant".into())
        );
        assert_eq!(kwargs["temperature"], serde_json::json!(0.7));
        assert!(kwargs.contains_key("tools"));
        assert!(!kwargs.contains_key("schedule_type"));
    }

    #[test]
    fn test_minimal_recipe() {
        let toml_str = r#"name = "bare""#;
        let recipe = load_recipe(toml_str).expect("minimal recipe should parse");
        assert_eq!(recipe.name, "bare");
        assert!(recipe.model.is_none());
        assert!(recipe.tools.is_none());
        let kwargs = recipe.to_builder_kwargs();
        assert_eq!(kwargs.len(), 1);
    }

    #[test]
    fn test_recipe_with_extra_keys() {
        let toml_str = r#"
name = "extended"
custom_field = "hello"
"#;
        let recipe = load_recipe(toml_str).unwrap();
        assert_eq!(
            recipe.raw.get("custom_field").unwrap(),
            &serde_json::json!("hello")
        );
    }
    #[test]
    fn test_load_shipped_sectioned_recipe() {
        let recipe = load_recipe(include_str!(
            "../../../../src/openjarvis/recipes/data/coding_benchmark.toml"
        ))
        .expect("shipped recipe should parse");

        assert_eq!(recipe.name, "coding-benchmark");
        assert!(recipe.agent_type.is_some());
        assert!(recipe
            .eval_benchmarks
            .as_ref()
            .is_some_and(|v| !v.is_empty()));
        assert!(recipe.raw.contains_key("recipe"));
        assert!(recipe.raw.contains_key("eval"));
    }

    #[test]
    fn test_load_all_shipped_recipes() {
        let data_dir = concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../../../src/openjarvis/recipes/data"
        );
        let mut paths: Vec<_> = std::fs::read_dir(data_dir)
            .unwrap()
            .map(|entry| entry.unwrap().path())
            .filter(|path| path.extension().and_then(|ext| ext.to_str()) == Some("toml"))
            .collect();
        paths.sort();

        assert_eq!(paths.len(), 8, "unexpected number of shipped recipes");

        for path in paths {
            let contents = std::fs::read_to_string(&path).unwrap();
            load_recipe(&contents).unwrap_or_else(|err| panic!("{}: {err}", path.display()));
        }
    }
}
