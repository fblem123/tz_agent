const hero = document.querySelector<HTMLElement>('.cover-hero')
const motion = window.matchMedia('(hover: hover) and (pointer: fine) and (prefers-reduced-motion: no-preference)')

if (hero) {
  let frame = 0
  let pointerX = 0
  let pointerY = 0

  const reset = () => {
    cancelAnimationFrame(frame)
    frame = 0
    hero.style.removeProperty('--cursor-x')
    hero.style.removeProperty('--cursor-y')
  }

  hero.addEventListener('pointermove', (event) => {
    if (!motion.matches || event.pointerType !== 'mouse') return
    pointerX = event.clientX
    pointerY = event.clientY
    if (frame) return
    frame = requestAnimationFrame(() => {
      frame = 0
      const { left, top, width, height } = hero.getBoundingClientRect()
      if (!width || !height) return
      hero.style.setProperty('--cursor-x', String((pointerX - left) / width * 2 - 1))
      hero.style.setProperty('--cursor-y', String((pointerY - top) / height * 2 - 1))
    })
  }, { passive: true })

  hero.addEventListener('pointerleave', reset)
  motion.addEventListener('change', reset)
}
