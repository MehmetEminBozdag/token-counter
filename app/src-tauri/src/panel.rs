//! macOS look of the menu-bar popover: the system's translucent HUD material cut to the shape of the panel and
//! its arrow (the material would otherwise fill the whole window), and a short fade while it rises into place.
//! Main thread only.
use objc2::rc::Retained;
use objc2::runtime::Bool;
use objc2::MainThreadMarker;
use objc2_app_kit::{
    NSAnimatablePropertyContainer, NSAnimationContext, NSAutoresizingMaskOptions, NSBezierPath, NSColor, NSImage,
    NSScreen, NSVisualEffectBlendingMode, NSVisualEffectMaterial, NSVisualEffectState, NSVisualEffectView, NSWindow,
    NSWindowOrderingMode, NSWorkspace,
};
use objc2_foundation::{NSPoint, NSRect, NSSize};
use std::cell::RefCell;

/// The strip above the panel that holds the arrow, and the panel's corner radius; both match styles.css.
const ARROW: f64 = 8.0;
const RADIUS: f64 = 16.0;
const RISE: f64 = 8.0;
const SECONDS: f64 = 0.18;

thread_local!(static MATERIAL: RefCell<Option<Retained<NSVisualEffectView>>> = const { RefCell::new(None) });

/// The material behind the web view, added on first use.
fn material(window: &NSWindow, mtm: MainThreadMarker) -> Option<Retained<NSVisualEffectView>> {
    MATERIAL.with(|m| {
        if m.borrow().is_none() {
            let content = window.contentView()?;
            let view = NSVisualEffectView::initWithFrame(mtm.alloc(), content.bounds());
            view.setMaterial(NSVisualEffectMaterial::HUDWindow);
            view.setBlendingMode(NSVisualEffectBlendingMode::BehindWindow);
            view.setState(NSVisualEffectState::Active);
            // at full strength the material hides whatever is behind it (measured: nothing shows through)
            view.setAlphaValue(0.84);
            view.setAutoresizingMask(NSAutoresizingMaskOptions::ViewWidthSizable | NSAutoresizingMaskOptions::ViewHeightSizable);
            content.addSubview_positioned_relativeTo(&view, NSWindowOrderingMode::Below, None);
            *m.borrow_mut() = Some(view);
        }
        m.borrow().clone()
    })
}

/// Rounded panel, plus a triangle pointing up at `arrow` points from the left edge.
pub fn mask(size: NSSize, arrow: Option<f64>) -> Retained<NSImage> {
    let draw = block2::RcBlock::new(move |_: NSRect| {
        NSColor::blackColor().set();
        let top = if arrow.is_some() { size.height - ARROW } else { size.height };
        let panel = NSRect::new(NSPoint::new(0.0, 0.0), NSSize::new(size.width, top));
        NSBezierPath::bezierPathWithRoundedRect_xRadius_yRadius(panel, RADIUS, RADIUS).fill();
        if let Some(x) = arrow {
            // half the diagonal of the 12 pt square styles.css turns into the arrow
            let half = 6.0 * std::f64::consts::SQRT_2;
            let tri = NSBezierPath::bezierPath();
            tri.moveToPoint(NSPoint::new(x - half, top));
            tri.lineToPoint(NSPoint::new(x, top + half));
            tri.lineToPoint(NSPoint::new(x + half, top));
            tri.closePath();
            tri.fill();
        }
        Bool::YES
    });
    NSImage::imageWithSize_flipped_drawingHandler(size, false, &draw)
}

/// Before showing: place the (still hidden, transparent) window a little low (above would be in the menu bar, where
/// AppKit does not let a window go). `x`, `y` = its final top-left corner
/// in points from the top-left of the primary display. Returns where it should end up.
pub fn prepare(window: &NSWindow, x: f64, y: f64, arrow: Option<f64>) -> Option<NSRect> {
    let mtm = MainThreadMarker::new()?;
    let size = window.frame().size;
    let primary = NSScreen::screens(mtm).firstObject()?.frame().size.height;
    let end = NSRect::new(NSPoint::new(x, primary - y - size.height), size);
    if let Some(view) = material(window, mtm) {
        view.setMaskImage(Some(&mask(size, arrow)));
    }
    window.setAlphaValue(0.0);
    window.setFrame_display(NSRect::new(NSPoint::new(end.origin.x, end.origin.y - RISE), size), false);
    Some(end)
}

/// After showing: fade in while rising into place (at once when the system asks for less motion).
pub fn reveal(window: &NSWindow, end: NSRect) {
    window.invalidateShadow(); // it follows the mask's shape
    let still = NSWorkspace::sharedWorkspace().accessibilityDisplayShouldReduceMotion();
    NSAnimationContext::beginGrouping();
    NSAnimationContext::currentContext().setDuration(if still { 0.0 } else { SECONDS });
    let moving = window.animator();
    moving.setAlphaValue(1.0);
    moving.setFrame_display(end, true);
    NSAnimationContext::endGrouping();
}
