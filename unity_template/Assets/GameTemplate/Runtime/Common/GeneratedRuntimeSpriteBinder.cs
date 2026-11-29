using System;
using System.Collections.Generic;
using UnityEngine;

namespace TeamIdle.GameTemplate.Common
{
    public sealed class GeneratedRuntimeSpriteBinder : MonoBehaviour
    {
        [Serializable]
        private sealed class SpriteBinding
        {
            public string assetId = string.Empty;
            public string objectPrefix = string.Empty;
            public Sprite sprite;
            public RuntimeAnimatorController animationController;
            public bool tileBackground;
        }

        [SerializeField]
        private List<SpriteBinding> bindings = new();

        private float nextScanTime;

        public void Register(
            string assetId,
            string objectPrefix,
            Sprite sprite,
            RuntimeAnimatorController animationController = null,
            bool tileBackground = false
        )
        {
            if (string.IsNullOrWhiteSpace(objectPrefix) || sprite == null)
            {
                return;
            }

            var binding = bindings.Find(item =>
                item.assetId == assetId && item.objectPrefix == objectPrefix
            );
            if (binding == null)
            {
                binding = new SpriteBinding();
                bindings.Add(binding);
            }

            binding.assetId = assetId;
            binding.objectPrefix = objectPrefix;
            binding.sprite = sprite;
            binding.animationController = animationController;
            binding.tileBackground = tileBackground;
            ApplyBindings();
        }

        private void LateUpdate()
        {
            if (Time.unscaledTime < nextScanTime)
            {
                return;
            }

            nextScanTime = Time.unscaledTime + 0.25f;
            ApplyBindings();
        }

        private void ApplyBindings()
        {
            if (bindings.Count == 0 || !gameObject.scene.IsValid())
            {
                return;
            }

            foreach (var root in gameObject.scene.GetRootGameObjects())
            {
                foreach (var renderer in root.GetComponentsInChildren<SpriteRenderer>(true))
                {
                    if (renderer.name == "GeneratedBackgroundTile")
                    {
                        continue;
                    }
                    SpriteBinding selected = null;
                    foreach (var binding in bindings)
                    {
                        if (binding.sprite == null || !MatchesBinding(renderer.transform, binding))
                        {
                            continue;
                        }
                        if (
                            selected == null
                            || binding.objectPrefix.Length > selected.objectPrefix.Length
                        )
                        {
                            selected = binding;
                        }
                    }

                    if (selected == null)
                    {
                        continue;
                    }

                    if (selected.tileBackground)
                    {
                        ApplyTiledBackground(renderer, selected.sprite);
                        continue;
                    }

                    var driver = renderer.GetComponent<GeneratedSpriteAnimationDriver>();
                    var animator = renderer.GetComponent<Animator>();
                    if (selected.animationController != null)
                    {
                        if (animator == null)
                        {
                            animator = renderer.gameObject.AddComponent<Animator>();
                        }
                        if (animator.runtimeAnimatorController != selected.animationController)
                        {
                            AssignAspectFitSprite(renderer, selected.sprite);
                            animator.runtimeAnimatorController = selected.animationController;
                            renderer.color = Color.white;
                        }
                        animator.enabled = true;
                        if (driver == null)
                        {
                            driver =
                                renderer.gameObject.AddComponent<GeneratedSpriteAnimationDriver>();
                        }
                        driver.enabled = true;
                    }
                    else
                    {
                        if (driver != null)
                        {
                            driver.enabled = false;
                            if (animator != null)
                            {
                                animator.runtimeAnimatorController = null;
                            }
                        }
                        if (renderer.sprite != selected.sprite)
                        {
                            AssignAspectFitSprite(renderer, selected.sprite);
                            renderer.color = Color.white;
                        }
                    }
                }
            }
        }

        private static void AssignAspectFitSprite(SpriteRenderer renderer, Sprite sprite)
        {
            var previous = renderer.sprite;
            var natural = (Vector2)sprite.bounds.size;
            var scale = renderer.transform.lossyScale;
            var scaleX = Mathf.Abs(scale.x);
            var scaleY = Mathf.Abs(scale.y);
            if (natural.x <= 0f || natural.y <= 0f || scaleX <= 0f || scaleY <= 0f)
            {
                renderer.sprite = sprite;
                return;
            }

            var previousSize =
                previous == null ? natural
                : renderer.drawMode == SpriteDrawMode.Simple ? (Vector2)previous.bounds.size
                : renderer.size;
            var box = new Vector2(previousSize.x * scaleX, previousSize.y * scaleY);
            var fit =
                previous == null
                    ? Mathf.Min(scaleX, scaleY)
                    : Mathf.Min(box.x / natural.x, box.y / natural.y);
            renderer.sprite = sprite;
            if (previous == null && Mathf.Abs(scaleX - scaleY) <= 0.001f)
            {
                renderer.drawMode = SpriteDrawMode.Simple;
                return;
            }
            renderer.drawMode = SpriteDrawMode.Sliced;
            renderer.size = new Vector2(natural.x * fit / scaleX, natural.y * fit / scaleY);
        }

        private static void ApplyTiledBackground(SpriteRenderer source, Sprite sprite)
        {
            var existing = source.transform.Find("GeneratedBackgroundTile");
            var tileRenderer = existing != null ? existing.GetComponent<SpriteRenderer>() : null;
            var targetSize = tileRenderer == null ? (Vector2)source.bounds.size : tileRenderer.size;
            if (tileRenderer == null)
            {
                var localCenter = source.transform.InverseTransformPoint(source.bounds.center);
                var tile = new GameObject("GeneratedBackgroundTile", typeof(SpriteRenderer));
                tile.transform.SetParent(source.transform, false);
                tile.transform.localPosition = localCenter;
                var scale = source.transform.lossyScale;
                tile.transform.localScale = new Vector3(
                    Mathf.Approximately(scale.x, 0f) ? 1f : 1f / scale.x,
                    Mathf.Approximately(scale.y, 0f) ? 1f : 1f / scale.y,
                    1f
                );
                tileRenderer = tile.GetComponent<SpriteRenderer>();
                tileRenderer.sortingLayerID = source.sortingLayerID;
                tileRenderer.sortingOrder = source.sortingOrder;
            }
            tileRenderer.sprite = sprite;
            tileRenderer.drawMode = SpriteDrawMode.Tiled;
            tileRenderer.tileMode = SpriteTileMode.Continuous;
            tileRenderer.size = targetSize;
            tileRenderer.color = Color.white;
            source.enabled = false;
        }

        private static bool MatchesPrefix(Transform current, string prefix)
        {
            while (current != null)
            {
                if (current.name.StartsWith(prefix, StringComparison.Ordinal))
                {
                    return true;
                }
                current = current.parent;
            }
            return false;
        }

        private static bool MatchesBinding(Transform current, SpriteBinding binding)
        {
            if (binding.assetId != "player_sprite" || binding.objectPrefix != "Player")
            {
                return MatchesPrefix(current, binding.objectPrefix);
            }

            // An attack effect may be parented to Player. Only the player's own
            // renderer (or its immediate art child) should inherit player art.
            if (
                current.name == "Player"
                || current.name.StartsWith("Player_", StringComparison.Ordinal)
            )
            {
                return true;
            }

            var parent = current.parent;
            return parent != null
                && (
                    parent.name == "Player"
                    || parent.name.StartsWith("Player_", StringComparison.Ordinal)
                )
                && (current.name == "Art" || current.name == "Visual" || current.name == "Sprite");
        }
    }
}
