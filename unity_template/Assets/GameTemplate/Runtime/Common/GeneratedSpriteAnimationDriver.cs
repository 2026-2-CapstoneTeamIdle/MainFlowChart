using UnityEngine;

namespace TeamIdle.GameTemplate.Common
{
    [RequireComponent(typeof(SpriteRenderer), typeof(Animator))]
    public sealed class GeneratedSpriteAnimationDriver : MonoBehaviour
    {
        private Animator animator;
        private SpriteRenderer spriteRenderer;
        private Rigidbody2D body;
        private RuntimeAnimatorController activeController;
        private Vector3 previousPosition;
        private Color previousColor;
        private float hitUntil;
        private string currentState = string.Empty;

        private void Awake()
        {
            animator = GetComponent<Animator>();
            spriteRenderer = GetComponent<SpriteRenderer>();
            body = GetComponentInParent<Rigidbody2D>();
            previousPosition = transform.position;
            previousColor = spriteRenderer.color;
        }

        public void PlayHit(float duration = 0.25f)
        {
            hitUntil = Mathf.Max(hitUntil, Time.time + duration);
        }

        private void LateUpdate()
        {
            if (animator == null || animator.runtimeAnimatorController == null)
            {
                return;
            }

            if (activeController != animator.runtimeAnimatorController)
            {
                activeController = animator.runtimeAnimatorController;
                currentState = string.Empty;
            }

            var color = spriteRenderer.color;
            if (color != previousColor && color != Color.white)
            {
                PlayHit();
            }

            var movement = transform.position - previousPosition;
            var velocity = body == null ? Vector2.zero : body.linearVelocity;
            var moving = movement.sqrMagnitude > 0.000001f || velocity.sqrMagnitude > 0.0025f;
            var locomotion = HasState("walk") ? "walk" : "run";
            var nextState =
                Time.time < hitUntil ? "hit"
                : (Mathf.Abs(movement.y) > 0.02f || Mathf.Abs(velocity.y) > 0.2f)
                && HasState("jump")
                    ? "jump"
                : moving ? locomotion
                : "idle";
            if (currentState != nextState && HasState(nextState))
            {
                animator.Play(Animator.StringToHash("Base Layer." + nextState), 0, 0f);
                currentState = nextState;
            }

            previousPosition = transform.position;
            previousColor = color;
        }

        private bool HasState(string stateName) =>
            animator.HasState(0, Animator.StringToHash("Base Layer." + stateName));
    }
}
