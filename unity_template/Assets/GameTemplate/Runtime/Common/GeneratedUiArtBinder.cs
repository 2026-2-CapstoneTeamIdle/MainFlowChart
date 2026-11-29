using System;
using System.Collections.Generic;
using UnityEngine;

namespace TeamIdle.GameTemplate.Common
{
    public sealed class GeneratedUiArtBinder : MonoBehaviour
    {
        [Serializable]
        private sealed class UiArtBinding
        {
            public string assetId = string.Empty;
            public string objectPrefix = string.Empty;
            public Sprite sprite;
        }

        [SerializeField]
        private List<UiArtBinding> bindings = new();

        private float nextScanTime;

        public void Register(string assetId, string objectPrefix, Sprite sprite)
        {
            if (string.IsNullOrWhiteSpace(objectPrefix) || sprite == null)
            {
                return;
            }

            var binding = bindings.Find(item => item.assetId == assetId);
            if (binding == null)
            {
                binding = new UiArtBinding();
                bindings.Add(binding);
            }

            binding.assetId = assetId;
            binding.objectPrefix = objectPrefix;
            binding.sprite = sprite;
            ApplyBindings();
        }

        private void LateUpdate()
        {
            if (Time.unscaledTime < nextScanTime)
            {
                return;
            }

            nextScanTime = Time.unscaledTime + 0.5f;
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
                foreach (var image in root.GetComponentsInChildren<UnityEngine.UI.Image>(true))
                {
                    foreach (var binding in bindings)
                    {
                        if (
                            binding.sprite == null
                            || !image.name.StartsWith(
                                binding.objectPrefix,
                                StringComparison.Ordinal
                            )
                        )
                        {
                            continue;
                        }

                        if (
                            binding.assetId == "hud_panel_frame"
                            && !CanUsePanelFrame(image, binding.sprite)
                        )
                        {
                            image.sprite = null;
                            image.type = UnityEngine.UI.Image.Type.Simple;
                            image.color = new Color(0.035f, 0.06f, 0.12f, 1f);
                            image.raycastTarget = false;
                            continue;
                        }

                        if (image.sprite != binding.sprite)
                        {
                            image.sprite = binding.sprite;
                            image.type =
                                binding.assetId == "hud_panel_frame"
                                    ? UnityEngine.UI.Image.Type.Sliced
                                    : UnityEngine.UI.Image.Type.Simple;
                            image.preserveAspect = binding.assetId != "hud_panel_frame";
                            image.raycastTarget = false;
                        }
                        if (binding.assetId == "hud_panel_frame")
                        {
                            image.color = Color.white;
                            HideFallbackBacking(image);
                        }
                    }
                }
            }
        }

        public static bool CanUsePanelFrame(UnityEngine.UI.Image image, Sprite sprite)
        {
            if (image == null || sprite == null)
            {
                return false;
            }

            var panel = image.rectTransform;
            var bounds = panel.rect;
            ConfigurePanelFrameScale(image, sprite);
            var referencePixelsPerUnit =
                image.canvas == null ? 100f : image.canvas.referencePixelsPerUnit;
            var scale =
                Mathf.Max(0.01f, sprite.pixelsPerUnit / referencePixelsPerUnit)
                * image.pixelsPerUnitMultiplier;
            var horizontalInset = Mathf.Max(32f, sprite.border.x / scale, sprite.border.z / scale);
            var verticalInset = Mathf.Max(32f, sprite.border.y / scale, sprite.border.w / scale);
            if (
                bounds.width < horizontalInset * 2f + 120f
                || bounds.height < verticalInset * 2f + 40f
            )
            {
                return false;
            }

            var contentRoot = image.transform;
            if (
                contentRoot.childCount == 0
                && image.transform.parent != null
                && image.transform.parent.name.Contains("Panel", StringComparison.OrdinalIgnoreCase)
            )
            {
                contentRoot = image.transform.parent;
            }
            foreach (
                var graphic in contentRoot.GetComponentsInChildren<UnityEngine.UI.Graphic>(true)
            )
            {
                if (graphic == image || graphic.transform == contentRoot)
                {
                    continue;
                }

                var content = RectTransformUtility.CalculateRelativeRectTransformBounds(
                    panel,
                    graphic.rectTransform
                );
                if (
                    content.min.x < bounds.xMin + horizontalInset
                    || content.max.x > bounds.xMax - horizontalInset
                    || content.min.y < bounds.yMin + verticalInset
                    || content.max.y > bounds.yMax - verticalInset
                )
                {
                    return false;
                }
            }
            return true;
        }

        public static void ConfigurePanelFrameScale(UnityEngine.UI.Image image, Sprite sprite)
        {
            if (image == null || sprite == null)
            {
                return;
            }
            var referencePixelsPerUnit =
                image.canvas == null ? 100f : image.canvas.referencePixelsPerUnit;
            var pixelsPerUnit = Mathf.Max(0.01f, sprite.pixelsPerUnit / referencePixelsPerUnit);
            image.pixelsPerUnitMultiplier = Mathf.Max(
                1f,
                sprite.border.x / (32f * pixelsPerUnit),
                sprite.border.y / (32f * pixelsPerUnit),
                sprite.border.z / (32f * pixelsPerUnit),
                sprite.border.w / (32f * pixelsPerUnit)
            );
        }

        private static void HideFallbackBacking(UnityEngine.UI.Image decoration)
        {
            if (!decoration.name.StartsWith("HudArt_", StringComparison.Ordinal))
            {
                return;
            }

            var parent = decoration.transform.parent;
            if (
                parent == null
                || !parent.name.Contains("Panel", StringComparison.OrdinalIgnoreCase)
            )
            {
                return;
            }

            var backing = parent.GetComponent<UnityEngine.UI.Image>();
            if (backing == null || parent.GetComponent<UnityEngine.UI.Button>() != null)
            {
                return;
            }

            var color = backing.color;
            color.a = 0f;
            backing.color = color;
            backing.raycastTarget = false;
        }
    }
}
