import pytest
from tests.test_deploy_recipe import HarnessOrchestration, FakeRunner, python_adapter_recipe
from deploy.recipe import parse_recipe
from deploy.orchestrator import OrchestrationState


@pytest.mark.parametrize('next_id,explicit,expected', [
    ('model-b', None, None),
    ('model-b', 'new task', 'new task'),
    ('model-a', None, 'old task'),
    ('model-a', 'edited task', 'edited task'),
])
def test_prompt_is_bound_to_selected_model(tmp_path, next_id, explicit, expected):
    old = python_adapter_recipe()
    old['robot']['client']['config']['task_prompt'] = 'old task'
    orchestration = HarnessOrchestration(parse_recipe(old), tmp_path,
        model_config_id='model-a', runner_factory=lambda _n, _h: FakeRunner())
    orchestration.state = OrchestrationState.ROBOT_READY
    orchestration.mode = 'observe'
    replacement = python_adapter_recipe()
    replacement['model']['checkpoint'] = '/tmp/diagnostic-next-checkpoint'
    replacement['robot']['client']['config']['default_prompt'] = 'new default'
    replacement['robot']['client']['config'].pop('task_prompt', None)
    if explicit:
        replacement['robot']['client']['config']['task_prompt'] = explicit
    orchestration.switch_model(replacement, model_config_id=next_id)
    orchestration._operation_thread.join(timeout=3)
    assert orchestration.recipe.robot.client.config.get('task_prompt') == expected
    assert orchestration.recipe.robot.client.config['default_prompt'] == 'new default'
