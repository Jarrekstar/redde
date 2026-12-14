"""Exercise the installed Hermes plugin managers with disposable profiles, without any push.

Run inside a Hermes container with this checkout mounted read-only and HERMES_HOME
pointed to a temporary directory (never the live home). This is an integration
probe, not a pytest module, because it requires Hermes's own source tree.
"""
from pathlib import Path
import sys
import tempfile
from unittest import mock

from hermes_constants import set_hermes_home_override, reset_hermes_home_override
from hermes_cli.plugins import PluginManager, PluginManifest
from tools.registry import registry


def main():
    plugin_dir = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        profile = root / 'profiles' / 'mr-frog'
        profile.mkdir(parents=True)
        (root / 'config.yaml').write_text('plugins:\n  enabled: [redde-push]\n')
        (profile / 'config.yaml').write_text(
            'plugins:\n  enabled: [redde-push]\n  entries:\n'
            '    redde-push:\n      settings:\n        mode: tools_only\n')
        managers = [PluginManager(scope_key=str(path), owner_home=path) for path in (root, profile)]
        for manager in managers:
            manifest = PluginManifest(name='redde-push', source='user', path=str(plugin_dir))
            with mock.patch('hermes_cli.plugins_loader.run_with_load_deadline', side_effect=lambda _key, _ctx, run: run()):
                manager._load_plugin(manifest)
            item = manager._plugins['redde-push']
            assert item.enabled, item.error
        root_manager, profile_manager = managers
        root_module = root_manager._plugins['redde-push'].module
        profile_module = profile_manager._plugins['redde-push'].module
        assert root_module is not profile_module
        assert root_module._plugin_ctx is not None
        assert profile_module._plugin_ctx is None
        root_hooks = {name: len(cbs) for name, cbs in root_manager._hooks.items()}
        profile_hooks = {name: len(cbs) for name, cbs in profile_manager._hooks.items()}
        assert root_hooks.get('post_llm_call') == 1, root_hooks
        assert profile_hooks == {'pre_tool_call': 2}, profile_hooks
        assert len(root_manager._middleware['llm_execution']) == 3
        assert not profile_manager._middleware
        for home, manager in ((root, root_manager), (profile, profile_manager)):
            token = set_hermes_home_override(home)
            try:
                names = set(registry.get_all_tool_names())
                assert {'redde_show', 'redde_list', 'redde_mail'} <= names
                definitions = registry.get_definitions({'redde_show', 'redde_list'}, quiet=True)
                offered = {definition['function']['name'] for definition in definitions}
                assert {'redde_show', 'redde_list'} <= offered, offered
                result_data = registry.dispatch('redde_list', {'action': 'show'})
                assert 'error' not in str(result_data).lower(), result_data
                result = manager.invoke_hook('pre_tool_call', tool_name='redde_mail', args={'action': 'send'})
                assert sum(r.get('action') == 'approve' for r in result if isinstance(r, dict)) == 1, result
                print(home.name, 'tools', len(names), 'mail approvals', len(result))
            finally:
                reset_hermes_home_override(token)
        print('root hooks', root_hooks)
        print('profile hooks', profile_hooks)
        print('OK: scoped managers preserve safety and do not duplicate notification hooks')


if __name__ == '__main__':
    main()
