using System.Collections;
using NUnit.Framework;
using TeamIdle.GameTemplate.Common;
using UnityEngine;
using UnityEngine.TestTools;

namespace TeamIdle.GameTemplate.VisualTests
{
    public sealed class UiArtBindingTests
    {
        [UnityTest]
        public IEnumerator SmallHudFrameUsesReadableBackingAndRecoversWhenResized()
        {
            var host = new GameObject("UiArtBindingHost");
            var binder = host.AddComponent<GeneratedUiArtBinder>();
            var texture = new Texture2D(128, 128);
            var sprite = Sprite.Create(
                texture,
                new Rect(0f, 0f, 128f, 128f),
                Vector2.zero,
                100f,
                0,
                SpriteMeshType.FullRect,
                new Vector4(32f, 32f, 32f, 32f)
            );
            var panel = new GameObject("HudArt_StatusPanel", typeof(RectTransform));
            var image = panel.AddComponent<UnityEngine.UI.Image>();
            image.rectTransform.sizeDelta = new Vector2(240f, 64f);
            binder.Register("hud_panel_frame", "HudArt_", sprite);
            yield return null;

            Assert.That(image.sprite, Is.Null);
            Assert.That(image.color.a, Is.EqualTo(1f));

            image.rectTransform.sizeDelta = new Vector2(240f, 120f);
            yield return new WaitForSecondsRealtime(0.6f);
            Assert.That(image.sprite, Is.EqualTo(sprite));

            Object.Destroy(panel);
            Object.Destroy(host);
            Object.Destroy(sprite);
            Object.Destroy(texture);
        }

        [UnityTest]
        public IEnumerator BindsAnImageCreatedAfterTheAssetIsRegistered()
        {
            var host = new GameObject("UiArtBindingHost");
            var binder = host.AddComponent<GeneratedUiArtBinder>();
            var texture = new Texture2D(2, 2);
            var sprite = Sprite.Create(texture, new Rect(0f, 0f, 2f, 2f), Vector2.zero);
            binder.Register("hud_icon_health", "HudIconHealth", sprite);

            var imageObject = new GameObject("HudIconHealthRuntime", typeof(RectTransform));
            var image = imageObject.AddComponent<UnityEngine.UI.Image>();
            yield return null;

            Assert.That(image.sprite, Is.EqualTo(sprite));
            Assert.That(image.raycastTarget, Is.False);

            Object.Destroy(imageObject);
            Object.Destroy(host);
            Object.Destroy(sprite);
            Object.Destroy(texture);
        }

        [UnityTest]
        public IEnumerator LargeSourceBorderFitsAReadableHudPanel()
        {
            var host = new GameObject("UiArtBindingHost");
            var binder = host.AddComponent<GeneratedUiArtBinder>();
            var texture = new Texture2D(512, 512);
            var sprite = Sprite.Create(
                texture,
                new Rect(0f, 0f, 512f, 512f),
                Vector2.zero,
                100f,
                0,
                SpriteMeshType.FullRect,
                new Vector4(128f, 128f, 128f, 128f)
            );
            var panel = new GameObject("HudArt_StatusPanel", typeof(RectTransform));
            var image = panel.AddComponent<UnityEngine.UI.Image>();
            image.rectTransform.sizeDelta = new Vector2(240f, 120f);
            binder.Register("hud_panel_frame", "HudArt_", sprite);
            yield return null;

            Assert.That(image.sprite, Is.EqualTo(sprite));
            Assert.That(image.pixelsPerUnitMultiplier, Is.EqualTo(4f));

            Object.Destroy(panel);
            Object.Destroy(host);
            Object.Destroy(sprite);
            Object.Destroy(texture);
        }
    }
}
